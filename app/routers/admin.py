import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, text, desc
from sqlalchemy.orm import Session

from .. import models, schemas
from ..auth import create_access_token, get_current_admin, get_current_super_admin, hash_password, verify_password
from ..database import get_db
from ..limiter import limiter


import random
import string

class AdminCreate(BaseModel):
    email: str
    password: str
    role: str = "atendente"

class CouponCreate(BaseModel):
    code: str | None = None        # None = gera automaticamente
    type: str = "percent"          # "percent" | "full_discount" | "free_shipping" (legado)
    value: float = 0               # percentual 0-100 (type=percent)
    free_shipping: bool = False    # frete grátis independente do percentual
    hours: int | None = 48         # None = sem expiração
    start_inactive: bool = False   # cria desligado; vale só depois de ativar

router = APIRouter(prefix="/admin", tags=["admin"])


def _gen_code(length: int = 8) -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=length))


@router.post("/login", response_model=schemas.Token)
@limiter.limit("30/hour")
def login(request: Request, payload: schemas.AdminLogin, db: Session = Depends(get_db)):
    admin = db.query(models.AdminUser).filter(func.lower(models.AdminUser.email) == payload.email.lower()).first()
    if not admin or not verify_password(payload.password, admin.hashed_password):
        raise HTTPException(401, "Email ou senha inválidos")
    token = create_access_token({"sub": admin.email, "type": "admin"})
    return {"access_token": token}


def _pct_to_score(pct: float) -> str:
    if pct >= 90: return "JDM MASTER"
    if pct >= 85: return "EXCELENTE"
    if pct >= 70: return "BOM"
    if pct >= 50: return "MEDIANO"
    if pct >= 10: return "RUIM"
    return "PÉSSIMO"

@router.get("/me")
def me(admin: models.AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    # Auto-concluir vencidos antes de calcular score
    from .chamados import _auto_conclude as _ac
    active = db.query(models.Chamado).filter(
        models.Chamado.status.in_(["em_andamento", "aberto"])
    ).all()
    _ac(db, active)

    # Média dos índices de score de todos os chamados concluídos
    score_order = ["JDM MASTER", "EXCELENTE", "BOM", "MEDIANO", "RUIM", "PÉSSIMO"]
    concluded = (
        db.query(models.Chamado)
        .filter(models.Chamado.status == "concluido")
        .all()
    )
    if concluded:
        # Chamados sem score (histórico anterior à migração) contam como PÉSSIMO
        indices = [
            score_order.index(c.score) if c.score in score_order else 5
            for c in concluded
        ]
        score = score_order[round(sum(indices) / len(indices))]
    else:
        score = None
    return {"email": admin.email, "role": admin.role or "super", "score": score}


@router.delete("/customers/{email}/pulls")
def clear_customer_pulls(email: str, db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    customer = db.query(models.Customer).filter(func.lower(models.Customer.email) == email.lower()).first()
    if not customer:
        raise HTTPException(404, "Cliente não encontrado")
    orders = db.query(models.Order).filter(models.Order.customer_id == customer.id).all()
    deleted = 0
    for order in orders:
        for item in order.items:
            for pull in item.pulls:
                db.delete(pull)
                deleted += 1
    db.commit()
    return {"ok": True, "deleted": deleted}


@router.post("/create-admin")
def create_admin(payload: AdminCreate, db: Session = Depends(get_db), _super=Depends(get_current_super_admin)):
    if db.query(models.AdminUser).filter(models.AdminUser.email == payload.email).first():
        raise HTTPException(400, "Email já cadastrado")
    user = models.AdminUser(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)
    db.commit()
    return {"ok": True, "email": payload.email, "role": payload.role}


@router.post("/migrate-customer-plate")
def migrate_customer_plate(db: Session = Depends(get_db)):
    try:
        db.execute(text("ALTER TABLE customers ADD COLUMN plate VARCHAR UNIQUE"))
        db.commit()
        return {"ok": True, "msg": "Coluna plate adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-collection-reward")
def migrate_collection_reward(db: Session = Depends(get_db)):
    try:
        db.execute(text("ALTER TABLE collections ADD COLUMN reward_image TEXT"))
        db.commit()
        return {"ok": True, "msg": "Coluna reward_image adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-product-stock")
def migrate_product_stock(db: Session = Depends(get_db)):
    try:
        db.execute(text("ALTER TABLE products ADD COLUMN stock INTEGER"))
        db.commit()
        return {"ok": True, "msg": "Coluna stock adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-chamado-score")
def migrate_chamado_score(db: Session = Depends(get_db)):
    results = []
    for col, ddl in [
        ("score", "ALTER TABLE chamados ADD COLUMN score VARCHAR"),
        ("completed_at", "ALTER TABLE chamados ADD COLUMN completed_at TIMESTAMP"),
    ]:
        try:
            db.execute(text(ddl))
            db.commit()
            results.append(f"{col}: ok")
        except Exception as e:
            db.rollback()
            results.append(f"{col}: {e}")
    return {"results": results}


@router.post("/migrate-admin-role")
def migrate_admin_role(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE admin_users ADD COLUMN role VARCHAR DEFAULT 'super'"))
        db.commit()
        return {"ok": True, "msg": "Coluna role adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-chamado-conta")
def migrate_chamado_conta(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE chamados ADD COLUMN conta_id INTEGER REFERENCES contas(id)"))
        db.commit()
        return {"ok": True, "msg": "Coluna conta_id adicionada a chamados"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-miniature-type")
def migrate_miniature_type(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE products ADD COLUMN miniature_type VARCHAR"))
        db.commit()
        return {"ok": True, "msg": "Coluna miniature_type adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-images-column")
def migrate_images_column(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    """Adiciona coluna images à tabela products se não existir."""
    try:
        db.execute(text("ALTER TABLE products ADD COLUMN images JSON"))
        db.commit()
        return {"ok": True, "msg": "Coluna images adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/seed-packs")
def seed_packs(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    """Cria os 3 pacotes padrão se ainda não existirem."""
    packs_data = [
        dict(name="Pack Solo", brand="ARPUS Collectibles", category="pacotes",
             price=11.99, description="1 carta por pack. Cada abertura pode surpreender.",
             is_pack=True, rating=5.0, reviews=0, specs=[],
             cfg=dict(min_cards=1, max_cards=1, holo_guaranteed=False, ultra_possible=True)),
        dict(name="Pack Trio", brand="ARPUS Collectibles", category="pacotes",
             price=29.97, description="3 cartas por pack. Mais chances, mais surpresas.",
             is_pack=True, rating=5.0, reviews=0, specs=[],
             cfg=dict(min_cards=3, max_cards=3, holo_guaranteed=False, ultra_possible=True)),
        dict(name="Pack Sexteto", brand="ARPUS Collectibles", category="pacotes",
             price=53.94, description="6 cartas por pack. Garante pelo menos 1 Rara.",
             is_pack=True, rating=5.0, reviews=0, specs=[],
             cfg=dict(min_cards=6, max_cards=6, holo_guaranteed=True, ultra_possible=True)),
    ]
    created = []
    for data in packs_data:
        cfg = data.pop("cfg")
        existing = db.query(models.Product).filter(models.Product.name == data["name"]).first()
        if not existing:
            product = models.Product(**data, bonus_card_enabled=False)
            db.add(product)
            db.flush()
            db.add(models.PackConfig(product_id=product.id, **cfg))
            created.append(data["name"])
    db.commit()
    return {"created": created}


@router.post("/contas/merge-duplicates")
def merge_duplicate_contas(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    """Junta contas com o mesmo nome: mantém a mais antiga, reatribui chamados e soma valores."""
    from collections import defaultdict
    all_contas = db.query(models.Conta).order_by(models.Conta.id).all()
    by_name = defaultdict(list)
    for c in all_contas:
        by_name[c.buyer_name.strip().lower()].append(c)

    merged = 0
    for name, group in by_name.items():
        if len(group) <= 1:
            continue
        keep = group[0]  # mais antiga (menor id)
        duplicates = group[1:]
        for dup in duplicates:
            # Reatribui chamados
            db.query(models.Chamado).filter(models.Chamado.conta_id == dup.id).update({"conta_id": keep.id})
            # Soma valores
            keep.transferred += dup.transferred
            keep.spent += dup.spent
            db.delete(dup)
            merged += 1
    db.commit()
    return {"ok": True, "merged": merged}


@router.post("/migrate-chamado-scheduled")
def migrate_chamado_scheduled(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE chamados ADD COLUMN scheduled_at TIMESTAMP"))
        db.commit()
        return {"ok": True, "msg": "Coluna scheduled_at adicionada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-collection-claims")
def migrate_collection_claims(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("""
            CREATE TABLE IF NOT EXISTS collection_claims (
                id SERIAL PRIMARY KEY,
                customer_id INTEGER REFERENCES customers(id),
                collection_id INTEGER REFERENCES collections(id),
                address TEXT NOT NULL,
                claimed_at TIMESTAMP DEFAULT NOW()
            )
        """))
        db.commit()
        return {"ok": True, "msg": "Tabela collection_claims criada"}
    except Exception as e:
        db.rollback()
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-customer-profile")
def migrate_customer_profile(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    """Adiciona as colunas de perfil completo à tabela customers."""
    columns = [
        ("last_name", "ALTER TABLE customers ADD COLUMN last_name VARCHAR"),
        ("phone", "ALTER TABLE customers ADD COLUMN phone VARCHAR"),
        ("cpf", "ALTER TABLE customers ADD COLUMN cpf VARCHAR UNIQUE"),
        ("birth_date", "ALTER TABLE customers ADD COLUMN birth_date VARCHAR"),
        ("address_cep", "ALTER TABLE customers ADD COLUMN address_cep VARCHAR"),
        ("address_street", "ALTER TABLE customers ADD COLUMN address_street VARCHAR"),
        ("address_number", "ALTER TABLE customers ADD COLUMN address_number VARCHAR"),
        ("address_complement", "ALTER TABLE customers ADD COLUMN address_complement VARCHAR"),
        ("address_neighborhood", "ALTER TABLE customers ADD COLUMN address_neighborhood VARCHAR"),
        ("address_city", "ALTER TABLE customers ADD COLUMN address_city VARCHAR"),
        ("address_state", "ALTER TABLE customers ADD COLUMN address_state VARCHAR"),
    ]
    results = []
    for col, ddl in columns:
        try:
            db.execute(text(ddl))
            db.commit()
            results.append(f"{col}: ok")
        except Exception as e:
            db.rollback()
            results.append(f"{col}: {e}")
    return {"results": results}


class ChangePasswordPayload(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
def change_password(
    payload: ChangePasswordPayload,
    db: Session = Depends(get_db),
    admin: models.AdminUser = Depends(get_current_admin),
):
    if not verify_password(payload.current_password, admin.hashed_password):
        raise HTTPException(400, "Senha atual incorreta")
    if len(payload.new_password) < 8:
        raise HTTPException(400, "Nova senha precisa ter no mínimo 8 caracteres")
    admin.hashed_password = hash_password(payload.new_password)
    db.commit()
    return {"ok": True}


@router.get("/customers/list")
def customers_list(
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    customers = db.query(models.Customer).order_by(models.Customer.created_at.desc()).all()
    favs = {f.customer_id: f for f in db.query(models.CustomerFavorites).all()}
    return [
        {
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "plate": c.plate,
            "profile_complete": c.address_cep is not None,
            "address_city": c.address_city,
            "address_state": c.address_state,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "favorite_cars": list(favs[c.id].cars or []) if c.id in favs else [],
            "favorite_style": favs[c.id].style if c.id in favs else None,
        }
        for c in customers
    ]


# ── Sorteio de placas ────────────────────────────────────────────────────────
# Concorrem todas as placas com cadastro completo. O sorteio é feito aqui no
# servidor (não no navegador) e quem já ganhou fica de fora dos próximos.
RAFFLE_LOCK_MINUTES = 0  # trava entre um sorteio e outro (0 = sem trava, fase de teste)


def _full_name(c: models.Customer) -> str:
    return f"{c.name or ''} {c.last_name or ''}".strip() or "Cliente"


def _raffle_pool(db: Session) -> list[models.Customer]:
    won = {cid for (cid,) in db.query(models.RaffleDraw.customer_id)}
    return [
        c for c in db.query(models.Customer)
        .filter(models.Customer.plate.isnot(None), models.Customer.address_cep.isnot(None))
        .order_by(models.Customer.id)
        if c.plate and c.id not in won
    ]


def _raffle_state(db: Session) -> dict:
    draws = db.query(models.RaffleDraw).order_by(models.RaffleDraw.id.desc()).all()
    next_at = None
    if RAFFLE_LOCK_MINUTES and draws:
        from datetime import timedelta
        nxt = draws[0].drawn_at + timedelta(minutes=RAFFLE_LOCK_MINUTES)
        if nxt > datetime.utcnow():
            next_at = nxt.isoformat() + "Z"
    return {
        "lock_minutes": RAFFLE_LOCK_MINUTES,
        "next_draw_at": next_at,
        "pool": [{"plate": c.plate, "name": _full_name(c)} for c in _raffle_pool(db)],
        "history": [
            {"id": d.id, "plate": d.plate, "name": d.name, "eligible": d.eligible,
             "drawn_at": d.drawn_at.isoformat() + "Z"}
            for d in draws
        ],
    }


@router.get("/raffle")
def raffle_state(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    return _raffle_state(db)


@router.post("/raffle/draw")
def raffle_draw(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    import secrets

    # Trava a tabela de sorteios: dois cliques ao mesmo tempo não sorteiam duas vezes
    if db.bind.dialect.name == "postgresql":
        db.execute(text("LOCK TABLE raffle_draws IN EXCLUSIVE MODE"))
    state = _raffle_state(db)
    if state["next_draw_at"]:
        raise HTTPException(429, "Aguarde a trava de tempo para sortear de novo")
    pool = _raffle_pool(db)
    if not pool:
        raise HTTPException(400, "Todas as placas com cadastro completo já foram sorteadas. Zere o histórico para recomeçar.")
    winner = secrets.choice(pool)
    draw = models.RaffleDraw(customer_id=winner.id, plate=winner.plate, name=_full_name(winner), eligible=len(pool))
    db.add(draw)
    db.commit()
    db.refresh(draw)
    return {
        "winner": {"plate": draw.plate, "name": draw.name, "eligible": draw.eligible,
                   "drawn_at": draw.drawn_at.isoformat() + "Z"},
        "state": _raffle_state(db),
    }


@router.delete("/raffle/history")
def raffle_reset(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    db.query(models.RaffleDraw).delete(synchronize_session=False)
    db.commit()
    return _raffle_state(db)


@router.get("/customers/{customer_id}/collections")
def customer_collections(
    customer_id: int,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    """Como estão as coleções de um cliente: carta por carta, o que ele tem
    (e quantas), o que falta, e se já completou ou resgatou o prêmio."""
    from collections import Counter

    from sqlalchemy.orm import selectinload

    from ..collection_race import exclusive_ids
    from .cards import card_image_url

    customer = db.get(models.Customer, customer_id)
    if not customer:
        raise HTTPException(404, "Cliente não encontrado")

    counts = Counter(
        card_id for (card_id,) in db.query(models.CardPull.card_id)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
    )
    claimed = {
        cid for (cid,) in db.query(models.CollectionClaim.collection_id)
        .filter(models.CollectionClaim.customer_id == customer.id)
    }
    winners = {w.collection_id: w.customer_id for w in db.query(models.CollectionWinner)}
    exclusive = exclusive_ids(db)
    rarity_order = {r.id: i for i, r in enumerate(db.query(models.Rarity).order_by(models.Rarity.chance.desc()))}

    collections = (
        db.query(models.Collection)
        .options(selectinload(models.Collection.cards).selectinload(models.Card.rarity))
        .order_by(models.Collection.created_at.desc())
        .all()
    )
    out = []
    for col in collections:
        if not col.cards:
            continue
        cards = sorted(col.cards, key=lambda c: (rarity_order.get(c.rarity_id, 99), c.id))
        owned = sum(1 for c in cards if counts.get(c.id))
        winner = winners.get(col.id)
        out.append({
            "id": col.id,
            "name": col.name,
            "owned": owned,
            "total": len(cards),
            "complete": owned == len(cards),
            "claimed": col.id in claimed,
            "exclusive": col.id in exclusive,
            "won": winner == customer.id,
            "closed_by_other": winner is not None and winner != customer.id,
            "cards": [
                {
                    "id": c.id,
                    "name": c.name,
                    "image": card_image_url(c),
                    "rarity_label": c.rarity.label if c.rarity else c.rarity_id,
                    "rarity_color": c.rarity.color if c.rarity else None,
                    "quantity": counts.get(c.id, 0),
                }
                for c in cards
            ],
        })

    return {
        "id": customer.id,
        "name": f"{customer.name} {customer.last_name or ''}".strip(),
        "plate": customer.plate,
        "total_cards": sum(counts.values()),
        "collections": out,
    }


@router.get("/customers/ranking")
def customers_ranking(
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    rows = (
        db.query(
            models.Customer.id,
            models.Customer.name,
            models.Customer.email,
            models.Customer.plate,
            func.coalesce(
                func.sum(func.coalesce(models.Order.attributed_value, models.Order.total)), 0
            ).label("score"),
            func.count(models.Order.id).label("orders"),
        )
        .outerjoin(
            models.Order,
            (models.Order.customer_id == models.Customer.id) &
            (models.Order.status.in_(["pago", "pendente"]))
        )
        .group_by(models.Customer.id)
        .order_by(desc("score"))
        .all()
    )
    return [
        {
            "position": i + 1,
            "id": r.id,
            "name": r.name,
            "email": r.email,
            "plate": r.plate,
            "score": round(float(r.score), 2),
            "points": int(float(r.score) // 10),
            "orders": r.orders,
        }
        for i, r in enumerate(rows)
    ]


@router.get("/customers/by-plate/{plate}")
def customer_by_plate(
    plate: str,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    customer = db.query(models.Customer).filter(
        func.lower(models.Customer.plate) == plate.strip().lower()
    ).first()
    if not customer:
        raise HTTPException(404, "Nenhum cliente com essa placa")

    from collections import Counter
    all_pulls = (
        db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer.id)
        .all()
    )
    my_card_ids = {pull.card_id for pull in all_pulls}
    pull_counts = Counter(pull.card_id for pull in all_pulls)
    total_cards = len(all_pulls)

    collections = db.query(models.Collection).all()
    collection_progress = []
    for col in collections:
        col_card_ids = {c.id for c in col.cards}
        if not col_card_ids:
            continue
        owned = len(col_card_ids & my_card_ids)
        count = sum(pull_counts.get(cid, 0) for cid in col_card_ids)
        collection_progress.append({
            "name": col.name,
            "owned": owned,
            "total": len(col_card_ids),
            "count": count,
        })

    total_cards = sum(c["count"] for c in collection_progress)

    orders = (
        db.query(models.Order)
        .filter(models.Order.customer_id == customer.id, models.Order.status == "pago")
        .order_by(models.Order.created_at.desc())
        .all()
    )
    pack_history = []
    for order in orders:
        for item in order.items:
            product = db.get(models.Product, item.product_id)
            if not product or not product.is_pack:
                continue
            pulls = db.query(models.CardPull).filter(models.CardPull.order_item_id == item.id).all()
            if not pulls:
                continue
            pack_history.append({
                "date": order.created_at.strftime("%d/%m/%Y %H:%M") if order.created_at else "—",
                "pack_name": product.name,
                "cards": [
                    {"name": p.card.name, "rarity": p.card.rarity_id, "color": p.card.rarity.color}
                    for p in pulls if p.card
                ],
            })

    return {
        "id": customer.id,
        "name": customer.name,
        "email": customer.email,
        "plate": customer.plate,
        "profile_complete": customer.address_cep is not None,
        "phone": customer.phone,
        "address_city": customer.address_city,
        "address_state": customer.address_state,
        "total_cards": total_cards,
        "collections": collection_progress,
        "pack_history": pack_history,
    }


class GiftPacksPayload(BaseModel):
    customer_id: int
    pack_product_id: int
    quantity: int


@router.post("/gift-packs")
def gift_packs(
    payload: GiftPacksPayload,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    customer = db.get(models.Customer, payload.customer_id)
    if not customer:
        raise HTTPException(404, "Cliente não encontrado")
    product = db.get(models.Product, payload.pack_product_id)
    if not product or not product.is_pack:
        raise HTTPException(400, "Produto não é um pacote")
    if payload.quantity < 1 or payload.quantity > 50:
        raise HTTPException(400, "Quantidade inválida (1–50)")

    for _ in range(payload.quantity):
        order = models.Order(
            customer_id=customer.id,
            customer_email=customer.email,
            status="pendente",
            total=0.0,
        )
        db.add(order)
        db.flush()
        db.add(models.OrderItem(order_id=order.id, product_id=product.id, quantity=1, unit_price=0.0))

    db.commit()
    return {"ok": True, "sent": payload.quantity}


@router.post("/bootstrap")
def bootstrap(payload: schemas.AdminBootstrap, db: Session = Depends(get_db)):
    """Cria o primeiro admin. Exige ADMIN_BOOTSTRAP_KEY (env var) e só
    funciona se ainda não existir nenhum admin cadastrado."""
    bootstrap_key = os.getenv("ADMIN_BOOTSTRAP_KEY", "")
    if not bootstrap_key or payload.bootstrap_key != bootstrap_key:
        raise HTTPException(403, "Chave de bootstrap inválida")
    if db.query(models.AdminUser).count() > 0:
        raise HTTPException(403, "Já existe um admin cadastrado")
    admin = models.AdminUser(email=payload.email, hashed_password=hash_password(payload.password))
    db.add(admin)
    db.commit()
    return {"ok": True}


# ── CUPONS ────────────────────────────────────────────────────────────────────

@router.post("/coupons")
def create_coupon(
    payload: CouponCreate,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    code = (payload.code or _gen_code()).upper().strip()
    if db.query(models.Coupon).filter(models.Coupon.code == code).first():
        raise HTTPException(400, f"Código '{code}' já existe")
    from datetime import timedelta
    # full_discount: sempre 20 minutos, uso único (desativado após uso)
    if payload.type == "full_discount":
        expires_at = datetime.utcnow() + timedelta(minutes=20)
    elif payload.hours is not None:
        expires_at = datetime.utcnow() + timedelta(hours=payload.hours)
    else:
        expires_at = None
    coupon = models.Coupon(
        code=code,
        type=payload.type,
        value=payload.value,
        free_shipping=payload.free_shipping,
        expires_at=None if payload.start_inactive else expires_at,
        is_active=not payload.start_inactive,
    )
    db.add(coupon)
    db.commit()
    db.refresh(coupon)
    return _coupon_out(coupon)


@router.get("/coupons")
def list_coupons(
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    coupons = db.query(models.Coupon).order_by(models.Coupon.created_at.desc()).all()
    return [_coupon_out(c) for c in coupons]


class CouponActive(BaseModel):
    active: bool


@router.put("/coupons/{code}/active")
def set_coupon_active(
    code: str,
    payload: CouponActive,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    """Liga o cupom por 1 hora (desconto total: 20 min, uso único) ou desliga."""
    from datetime import timedelta
    coupon = db.query(models.Coupon).filter(models.Coupon.code == code.upper()).first()
    if not coupon:
        raise HTTPException(404, "Cupom não encontrado")
    coupon.is_active = payload.active
    if payload.active:
        minutes = 20 if coupon.type == "full_discount" else 60
        coupon.expires_at = datetime.utcnow() + timedelta(minutes=minutes)
    db.commit()
    db.refresh(coupon)
    return _coupon_out(coupon)


@router.delete("/coupons/{code}")
def delete_coupon(
    code: str,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    coupon = db.query(models.Coupon).filter(models.Coupon.code == code.upper()).first()
    if not coupon:
        raise HTTPException(404, "Cupom não encontrado")
    db.delete(coupon)
    db.commit()
    return {"ok": True}



def _coupon_out(c: models.Coupon) -> dict:
    return {
        "id": c.id,
        "code": c.code,
        "type": c.type,
        "value": c.value,
        "free_shipping": bool(c.free_shipping),
        "expires_at": c.expires_at.isoformat() if c.expires_at else None,
        "is_active": c.is_active,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


@router.post("/migrate-order-attributed-value")
def migrate_order_attributed_value(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE orders ADD COLUMN attributed_value FLOAT"))
        db.commit()
        return {"ok": True, "msg": "Coluna attributed_value adicionada a orders"}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


@router.post("/migrate-coupon-free-shipping")
def migrate_coupon_free_shipping(db: Session = Depends(get_db), _admin: models.AdminUser = Depends(get_current_admin)):
    try:
        db.execute(text("ALTER TABLE coupons ADD COLUMN free_shipping BOOLEAN DEFAULT FALSE"))
        db.commit()
        return {"ok": True, "msg": "Coluna free_shipping adicionada a coupons"}
    except Exception as e:
        return {"ok": False, "msg": str(e)}


