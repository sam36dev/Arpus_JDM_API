import json
import random
import secrets
import string
import urllib.request

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from .. import models, schemas
from ..auth import create_access_token, get_current_customer, hash_password, verify_password, CUSTOMER_TOKEN_EXPIRE_MINUTES
from ..database import get_db
from ..limiter import limiter
from ..collection_race import check_winners, draw_open_card, exclusive_ids, my_pulls, owned_card_ids, winner_of

class GoogleAuthIn(BaseModel):
    credential: str


def _valid_cpf(cpf: str) -> bool:
    digits = ''.join(c for c in cpf if c.isdigit())
    if len(digits) != 11 or len(set(digits)) == 1:
        return False
    total = sum(int(digits[i]) * (10 - i) for i in range(9))
    d1 = (total * 10 % 11) % 10
    if d1 != int(digits[9]):
        return False
    total = sum(int(digits[i]) * (11 - i) for i in range(10))
    d2 = (total * 10 % 11) % 10
    return d2 == int(digits[10])


def _generate_plate(db: Session) -> str:
    while True:
        letters = ''.join(random.choices(string.ascii_uppercase, k=3))
        digits = ''.join(random.choices(string.digits, k=4))
        plate = f"{letters}-{digits}"
        if not db.query(models.Customer).filter(models.Customer.plate == plate).first():
            return plate

router = APIRouter(prefix="/customers", tags=["customers"])


@router.post("/register", response_model=schemas.CustomerLoginOut)
@limiter.limit("3/2hours")
def register(request: Request, payload: schemas.CustomerRegister, db: Session = Depends(get_db)):
    exists = db.query(models.Customer).filter(func.lower(models.Customer.email) == payload.email.lower()).first()
    if exists:
        raise HTTPException(400, "Já existe uma conta com este email")
    customer = models.Customer(
        name=payload.name,
        last_name=payload.last_name,
        email=payload.email,
        hashed_password=hash_password(payload.password),
        plate=_generate_plate(db),
    )
    db.add(customer)
    db.commit()
    token = create_access_token({"sub": customer.email, "type": "customer"}, expires_minutes=CUSTOMER_TOKEN_EXPIRE_MINUTES)
    return {"access_token": token, "name": customer.name, "last_name": customer.last_name, "email": customer.email, "plate": customer.plate, "address_cep": None}


@router.post("/login", response_model=schemas.CustomerLoginOut)
@limiter.limit("5/2hours")
def login(request: Request, payload: schemas.CustomerLogin, db: Session = Depends(get_db)):
    customer = db.query(models.Customer).filter(func.lower(models.Customer.email) == payload.email.lower()).first()
    if not customer or not verify_password(payload.password, customer.hashed_password):
        raise HTTPException(401, "Email ou senha inválidos")
    if not customer.plate:
        customer.plate = _generate_plate(db)
        db.commit()
    token = create_access_token({"sub": customer.email, "type": "customer"}, expires_minutes=CUSTOMER_TOKEN_EXPIRE_MINUTES)
    return {"access_token": token, "name": customer.name, "last_name": customer.last_name, "email": customer.email, "plate": customer.plate, "address_cep": customer.address_cep}


@router.post("/auth/google", response_model=schemas.CustomerLoginOut)
def google_auth(payload: GoogleAuthIn, db: Session = Depends(get_db)):
    try:
        url = f"https://oauth2.googleapis.com/tokeninfo?id_token={payload.credential}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            info = json.loads(resp.read())
    except Exception:
        raise HTTPException(401, "Token Google inválido")
    email = info.get("email")
    if not email or info.get("email_verified") != "true":
        raise HTTPException(401, "Email Google não verificado")
    name = info.get("name") or email.split("@")[0]
    customer = db.query(models.Customer).filter(func.lower(models.Customer.email) == email.lower()).first()
    if not customer:
        customer = models.Customer(
            name=name,
            email=email,
            hashed_password=hash_password(secrets.token_hex(32)),
            plate=_generate_plate(db),
        )
        db.add(customer)
        db.commit()
    token = create_access_token({"sub": customer.email, "type": "customer"}, expires_minutes=CUSTOMER_TOKEN_EXPIRE_MINUTES)
    return {"access_token": token, "name": customer.name, "email": customer.email, "plate": customer.plate}


@router.get("/me", response_model=schemas.CustomerOut)
def me(customer: models.Customer = Depends(get_current_customer)):
    return customer


@router.get("/me/cards", response_model=list[schemas.CustomerCardOut])
def my_cards(
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    pulls = (
        db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
        .all()
    )

    by_card: dict[int, dict] = {}
    for pull in pulls:
        card = pull.card
        if card.id not in by_card:
            by_card[card.id] = {
                "card_id": card.id,
                "card_name": card.name,
                "card_image": card.image,
                "rarity_id": card.rarity_id,
                "rarity_label": card.rarity.label,
                "rarity_color": card.rarity.color,
                "quantity": 0,
            }
        by_card[card.id]["quantity"] += 1

    return list(by_card.values())


@router.post("/me/trade-card", response_model=schemas.TradeCardOut)
def trade_card(
    payload: schemas.TradeCardIn,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    pulls = (
        db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
        .filter(models.CardPull.card_id == payload.card_id)
        .all()
    )
    if len(pulls) < 5:
        raise HTTPException(400, "Você precisa de 5 cópias para trocar")

    for pull in pulls[:4]:
        db.delete(pull)

    pack = (
        db.query(models.Product)
        .filter(models.Product.is_pack == True, models.Product.name == "Pack Solo")
        .first()
    ) or (
        db.query(models.Product)
        .filter(models.Product.is_pack == True)
        .order_by(models.Product.price)
        .first()
    )
    if not pack:
        raise HTTPException(404, "Nenhum pacote disponível para troca")

    order = models.Order(status="pendente", total=0, customer_id=customer.id)
    db.add(order)
    db.flush()
    db.add(models.OrderItem(order_id=order.id, product_id=pack.id, quantity=1, unit_price=0))
    db.commit()

    return {"order_id": order.id, "pack_name": pack.name}


def _swap_out(card: models.Card) -> dict:
    return {
        "card_id": card.id, "card_name": card.name, "card_image": card.image,
        "rarity_id": card.rarity_id, "rarity_label": card.rarity.label, "rarity_color": card.rarity.color,
    }


@router.post("/me/swap-duplicates", response_model=schemas.SwapOut)
def swap_duplicates(
    payload: schemas.TradeCardIn,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    """3 ou mais cópias: troca 2 por 1 carta nova (de preferência uma que não tem)."""
    pulls = my_pulls(db, customer.id, payload.card_id)
    if len(pulls) < 3:
        raise HTTPException(400, "Você precisa de 3 cópias desta carta para trocar 2")
    card = draw_open_card(db, avoid=owned_card_ids(db, customer.id))
    if not card:
        raise HTTPException(404, "Nenhuma carta disponível para troca")
    keep, drop = pulls[-1], pulls[-2]
    keep.card_id = card.id  # a carta nova fica no lugar de uma das cópias
    db.delete(drop)
    db.commit()
    return _swap_out(card)


@router.post("/me/swap-closed", response_model=schemas.SwapOut)
def swap_closed_collection_card(
    payload: schemas.TradeCardIn,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    """Coleção exclusiva já completada por outra pessoa: cada carta dela
    vira 1 carta aleatória das coleções comuns."""
    card = db.get(models.Card, payload.card_id)
    closed = [
        col for col in (card.collections if card else [])
        if col.id in exclusive_ids(db) and winner_of(db, col.id)
    ]
    if not closed:
        raise HTTPException(400, "Esta carta só pode ser trocada depois que alguém completar a coleção dela")
    if any(winner_of(db, col.id).customer_id == customer.id for col in closed):
        raise HTTPException(400, "Você completou esta coleção: as cartas dela ficam com você")
    pulls = my_pulls(db, customer.id, payload.card_id)
    if not pulls:
        raise HTTPException(400, "Você não tem esta carta")
    new = draw_open_card(db, avoid=owned_card_ids(db, customer.id))
    if not new:
        raise HTTPException(404, "Nenhuma carta disponível para troca")
    pulls[-1].card_id = new.id
    db.commit()
    return _swap_out(new)


FAVORITE_STYLES = {"jdm", "tematico", "porsche", "ferrari", "outros"}


class FavoritesIn(BaseModel):
    cars: list[str] = []
    style: str | None = None


def _favorites_out(fav: models.CustomerFavorites | None) -> dict:
    return {"cars": list(fav.cars or []) if fav else [], "style": fav.style if fav else None}


@router.get("/me/favorites")
def my_favorites(
    customer: models.Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    return _favorites_out(db.get(models.CustomerFavorites, customer.id))


@router.put("/me/favorites")
def save_favorites(
    payload: FavoritesIn,
    customer: models.Customer = Depends(get_current_customer),
    db: Session = Depends(get_db),
):
    """Opcional: até 5 carros favoritos e 1 voto (JDM-Temático, Porsche, Ferrari ou Outros)."""
    cars = [c.strip()[:60] for c in payload.cars if c and c.strip()][:5]
    style = (payload.style or "").strip().lower() or None
    if style and style not in FAVORITE_STYLES:
        raise HTTPException(400, "Escolha JDM-Temático, Porsche, Ferrari ou Outros")
    fav = db.get(models.CustomerFavorites, customer.id)
    if not cars and not style:
        if fav:
            db.delete(fav)
            db.commit()
        return _favorites_out(None)
    fav = fav or models.CustomerFavorites(customer_id=customer.id)
    fav.cars = cars
    fav.style = style
    db.add(fav)
    db.commit()
    return _favorites_out(fav)


@router.get("/me/collections/won")
def my_won_collections(
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    return [w.collection_id for w in db.query(models.CollectionWinner).filter_by(customer_id=customer.id)]


@router.post("/me/complete-profile")
def complete_profile(
    payload: schemas.CompleteProfileIn,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    if not _valid_cpf(payload.cpf):
        raise HTTPException(400, "CPF inválido")
    digits = ''.join(c for c in payload.cpf if c.isdigit())
    cpf_conflict = db.query(models.Customer).filter(
        models.Customer.cpf == digits,
        models.Customer.id != customer.id,
    ).first()
    if cpf_conflict:
        raise HTTPException(400, "CPF já cadastrado")

    is_first_completion = customer.address_cep is None

    customer.phone = payload.phone
    customer.cpf = digits
    customer.birth_date = payload.birth_date
    customer.address_cep = payload.address_cep
    customer.address_street = payload.address_street
    customer.address_number = payload.address_number
    customer.address_complement = payload.address_complement
    customer.address_neighborhood = payload.address_neighborhood
    customer.address_city = payload.address_city
    customer.address_state = payload.address_state
    db.commit()

    order_id = None
    if is_first_completion:
        pack = (
            db.query(models.Product)
            .filter(models.Product.is_pack == True, models.Product.name == "Pack Solo")
            .first()
        ) or (
            db.query(models.Product)
            .filter(models.Product.is_pack == True)
            .order_by(models.Product.price)
            .first()
        )
        if pack:
            for i in range(5):
                order = models.Order(status="pendente", total=0, customer_id=customer.id)
                db.add(order)
                db.flush()
                db.add(models.OrderItem(order_id=order.id, product_id=pack.id, quantity=1, unit_price=0))
                if i == 0:
                    order_id = order.id
            db.commit()

    return {"ok": True, "order_id": order_id}


@router.get("/me/collections/claimed")
def my_claimed_collections(
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    claims = db.query(models.CollectionClaim).filter(
        models.CollectionClaim.customer_id == customer.id
    ).all()
    return [c.collection_id for c in claims]


@router.post("/me/collections/{collection_id}/claim")
def claim_collection(
    collection_id: int,
    payload: schemas.ClaimIn,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    collection = db.get(models.Collection, collection_id)
    if not collection:
        raise HTTPException(404, "Coleção não encontrada")

    existing = db.query(models.CollectionClaim).filter(
        models.CollectionClaim.customer_id == customer.id,
        models.CollectionClaim.collection_id == collection_id,
    ).first()
    if existing:
        raise HTTPException(400, "Você já resgatou a recompensa desta coleção")

    my_card_ids = {
        pull.card_id
        for pull in db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
        .all()
    }
    collection_card_ids = {c.id for c in collection.cards}
    if not collection_card_ids.issubset(my_card_ids):
        raise HTTPException(400, "Você ainda não completou esta coleção")
    if collection_id in exclusive_ids(db):
        # Só uma pessoa completa esta coleção
        check_winners(db, customer.id, collection_card_ids)
        winner = winner_of(db, collection_id)
        if not winner or winner.customer_id != customer.id:
            db.rollback()
            raise HTTPException(400, "Esta coleção já foi completada por outra pessoa. Só a primeira leva o prêmio")

    db.add(models.CollectionClaim(
        customer_id=customer.id,
        collection_id=collection_id,
        address=payload.address,
    ))

    plate = customer.plate or "sem placa"
    db.add(models.Chamado(
        title=f"{customer.name} da placa {plate} completou a coleção {collection.name}",
        description=f"Endereço de entrega:\n{payload.address}",
        hours=96,
        status="aberto",
    ))

    db.commit()
    return {"ok": True}


@router.get("/me/collections/progress")
def collection_progress(
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    my_card_ids = {
        pull.card_id
        for pull in db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
        .all()
    }
    collections = db.query(models.Collection).all()
    result = []
    for col in collections:
        col_card_ids = {c.id for c in col.cards}
        owned = len(col_card_ids & my_card_ids)
        result.append({"collection_id": col.id, "owned": owned, "total": len(col_card_ids)})
    return result


@router.get("/ranking")
def public_ranking(db: Session = Depends(get_db)):
    from sqlalchemy import case, literal
    score_expr = func.sum(
        func.coalesce(models.Order.attributed_value, models.Order.total)
    ).label("score")
    rows = (
        db.query(
            models.Customer,
            score_expr,
            func.count(models.Order.id).label("orders"),
        )
        .join(models.Order, models.Order.customer_id == models.Customer.id)
        .filter(models.Order.status.in_(["pago", "pendente"]))
        .group_by(models.Customer.id)
        .order_by(desc("score"))
        .limit(20)
        .all()
    )
    return [
        {
            "position": i + 1,
            "name": r.name,
            "plate": r.plate or "—",
            "score": round(float(score), 2),
            "points": int(float(score) // 10),
            "orders": orders,
        }
        for i, (r, score, orders) in enumerate(rows)
    ]

