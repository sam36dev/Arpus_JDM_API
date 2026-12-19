from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import models, schemas
from ..auth import get_current_admin, get_current_customer
from ..database import get_db
from ..collection_race import check_winners, gift_blocked
from ..pack_logic import bonus_card_count, is_bonus_item, open_bonus_cards, open_pack, sale_ended

router = APIRouter(prefix="/orders", tags=["orders"])


def _finalize_order(db: Session, order: models.Order) -> list[dict]:
    """Marca o pedido como pago e sorteia as cartas (pacotes + cartas bônus).
    Server-side, pra ninguém manipular o resultado pelo client."""
    if order.status == "pago":
        raise HTTPException(400, "Pedido já está pago")

    order.status = "pago"

    pulls_result = []
    drawn_ids: set[int] = set()
    # Cartas de brinde: 1 a cada R$ 39,99 em produtos, somando a compra toda (pacotes também).
    # A conta é feita no checkout. Pedido antigo, sem essa conta: vale a regra das miniaturas.
    saved = db.get(models.OrderBonus, order.id)
    if saved:
        n_bonus = saved.cards
    else:
        n_bonus = bonus_card_count(sum(
            (item.unit_price or 0) * item.quantity
            for item in order.items
            if is_bonus_item(db.get(models.Product, item.product_id))
        ))
    bonus_units = sorted(
        ((item.unit_price or 0, item.id, u) for item in order.items for u in range(item.quantity)),
        key=lambda x: -x[0],  # as cartas vão primeiro nos itens mais caros
    )
    bonus = {}
    for i, card in enumerate(open_bonus_cards(db, n_bonus if bonus_units else 0)):
        _, item_id, u = bonus_units[i % len(bonus_units)]
        bonus.setdefault((item_id, u), []).append(card)

    for item in order.items:
        product = db.get(models.Product, item.product_id)
        if not product:
            continue
        for unit_index in range(item.quantity):
            cards = (open_pack(db, product) if product.is_pack else []) + bonus.get((item.id, unit_index), [])
            for card in cards:
                pull = models.CardPull(order_item_id=item.id, unit_index=unit_index, card_id=card.id)
                db.add(pull)
                drawn_ids.add(card.id)
                pulls_result.append(
                    {
                        "order_item_id": item.id,
                        "card_id": card.id,
                        "card_name": card.name,
                        "card_image": card.image,
                        "rarity_id": card.rarity_id,
                        "rarity_label": card.rarity.label,
                        "rarity_color": card.rarity.color,
                    }
                )

    check_winners(db, order.customer_id, drawn_ids)
    db.commit()
    return pulls_result


def grant_gift_packs(db: Session, order: models.Order) -> int:
    """Quem compra um produto com brinde ganha 1 pacote por unidade, para abrir
    em Meus Pacotes. Vale mesmo depois que o pacote sai de venda."""
    if not order.customer_id:
        return 0
    given = 0
    for item in order.items:
        product = db.get(models.Product, item.product_id)
        promo = product.promo if product else None
        gift = promo.gift_pack if promo else None
        if not gift or not gift.is_pack or gift_blocked(db, gift):
            continue
        for _ in range(item.quantity):
            g = models.Order(
                customer_id=order.customer_id,
                customer_email=order.customer_email,
                status="pendente",
                total=0.0,
            )
            g.items = [models.OrderItem(product_id=gift.id, quantity=1, unit_price=0.0)]
            db.add(g)
            given += 1
    return given


@router.post("", response_model=schemas.OrderOut)
def create_order(
    payload: schemas.OrderCreate,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    if not payload.items:
        raise HTTPException(400, "O pedido precisa ter ao menos um item")

    total = 0.0
    order_items = []
    for item in payload.items:
        product = db.get(models.Product, item.product_id)
        if not product:
            raise HTTPException(404, f"Produto {item.product_id} não encontrado")
        if sale_ended(product):
            raise HTTPException(400, f"'{product.name}' não está mais à venda")
        if product.stock is not None and product.stock < item.quantity:
            raise HTTPException(400, f"Estoque insuficiente para '{product.name}' (disponível: {product.stock})")
        total += product.price * item.quantity
        if product.stock is not None:
            product.stock -= item.quantity
        order_items.append(
            models.OrderItem(
                product_id=product.id,
                quantity=item.quantity,
                unit_price=product.price,
            )
        )

    # Só o webhook da Asaas (ou o admin) libera o pedido
    order = models.Order(
        status="aguardando_pagamento",
        total=total,
        customer_id=customer.id,
        customer_email=customer.email,
    )
    order.items = order_items
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


@router.get("/me", response_model=list[schemas.OrderOut])
def my_orders(
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    return (
        db.query(models.Order)
        .filter(models.Order.customer_id == customer.id)
        .order_by(models.Order.created_at.desc())
        .all()
    )


@router.get("/{order_id}", response_model=schemas.OrderOut)
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Pedido não encontrado")
    return order


@router.post("/{order_id}/checkout")
def checkout(
    order_id: int,
    db: Session = Depends(get_db),
    customer: models.Customer = Depends(get_current_customer),
):
    """Abre um pacote já pago (ou presenteado). Não confirma pagamento."""
    order = db.get(models.Order, order_id, with_for_update=True)
    if not order:
        raise HTTPException(404, "Pedido não encontrado")
    if order.customer_id != customer.id:
        raise HTTPException(403, "Este pedido não pertence a você")
    if order.status == "aguardando_pagamento":
        raise HTTPException(402, "O pagamento deste pedido ainda não foi confirmado")
    if order.status != "pendente":
        raise HTTPException(400, "Este pedido não está disponível para abrir")

    pulls_result = _finalize_order(db, order)
    return {"ok": True, "pulls": pulls_result}


@router.post("/{order_id}/pay")
def mark_paid(
    order_id: int,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    """Confirmação manual de pagamento pelo admin (ex: pedidos sem checkout
    automático, suporte). Usa a mesma lógica de sorteio do checkout do cliente."""
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Pedido não encontrado")

    pulls_result = _finalize_order(db, order)
    return {"ok": True, "pulls": pulls_result}


@router.get("/{order_id}/pulls", response_model=list[schemas.CardPullOut])
def get_pulls(order_id: int, db: Session = Depends(get_db)):
    order = db.get(models.Order, order_id)
    if not order:
        raise HTTPException(404, "Pedido não encontrado")

    result = []
    for item in order.items:
        for pull in item.pulls:
            card = pull.card
            result.append(
                {
                    "order_item_id": item.id,
                    "card_id": card.id,
                    "card_name": card.name,
                    "card_image": card.image,
                    "rarity_id": card.rarity_id,
                    "rarity_label": card.rarity.label,
                    "rarity_color": card.rarity.color,
                }
            )
    return result
