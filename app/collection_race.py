"""Coleções com pack exclusivo (ex.: BATMAN): a primeira pessoa que completar
leva o prêmio, e a coleção fecha para todo mundo."""
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models


def exclusive_ids(db: Session) -> set[int]:
    return {
        cid for (cid,) in db.query(models.ProductPromo.collection_id)
        .filter(models.ProductPromo.collection_id.isnot(None))
    }


def winner_of(db: Session, collection_id: int) -> models.CollectionWinner | None:
    return db.get(models.CollectionWinner, collection_id)


def owned_card_ids(db: Session, customer_id: int) -> set[int]:
    return {
        card_id for (card_id,) in db.query(models.CardPull.card_id)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer_id)
    }


def check_winners(db: Session, customer_id: int | None, card_ids: set[int]) -> list[models.Collection]:
    """Depois de sortear cartas: se o cliente acabou de completar uma coleção
    exclusiva que ninguém completou, ele vence e a coleção fecha."""
    if not customer_id or not card_ids:
        return []
    exclusive = exclusive_ids(db)
    if not exclusive:
        return []
    candidates = (
        db.query(models.Collection)
        .filter(models.Collection.id.in_(exclusive))
        .filter(models.Collection.cards.any(models.Card.id.in_(card_ids)))
        .all()
    )
    won = []
    owned = None
    for col in candidates:
        if winner_of(db, col.id):
            continue
        need = {c.id for c in col.cards}
        if owned is None:
            db.flush()
            owned = owned_card_ids(db, customer_id)
        if not need or not need <= owned:
            continue
        try:
            with db.begin_nested():
                db.add(models.CollectionWinner(collection_id=col.id, customer_id=customer_id))
        except IntegrityError:
            continue  # outra pessoa completou no mesmo instante
        _close(db, col, customer_id)
        won.append(col)
    return won


def _close(db: Session, col: models.Collection, customer_id: int) -> None:
    now = datetime.utcnow()
    for promo in db.query(models.ProductPromo).filter(models.ProductPromo.collection_id == col.id):
        if promo.sale_ends_at is None or promo.sale_ends_at > now:
            promo.sale_ends_at = now  # pack da coleção sai de venda
    customer = db.get(models.Customer, customer_id)
    name = f"{customer.name} {customer.last_name or ''}".strip() if customer else "Cliente"
    plate = (customer.plate if customer else None) or "sem placa"
    db.add(models.Chamado(
        title=f"🏆 {name} (placa {plate}) completou primeiro a coleção {col.name}",
        description="Coleção encerrada: o pack dela saiu de venda e o brinde parou. "
                    "O prêmio vai para esta pessoa quando ela informar o endereço.",
        hours=96,
        status="aberto",
    ))


def draw_open_card(db: Session, avoid: set[int] | None = None) -> models.Card | None:
    """Carta aleatória das coleções comuns (nunca de coleção exclusiva),
    respeitando a chance de cada raridade. Prefere uma que não esteja em `avoid`."""
    import random

    exclusive = exclusive_ids(db)
    query = db.query(models.Card).filter(models.Card.collections.any())
    if exclusive:
        query = query.filter(~models.Card.collections.any(models.Collection.id.in_(exclusive)))
    pool = query.all()
    if not pool:
        return None
    rarities = [r for r in db.query(models.Rarity).all() if any(c.rarity_id == r.id for c in pool)]
    rarity = random.choices(rarities, weights=[r.chance for r in rarities], k=1)[0]
    same = [c for c in pool if c.rarity_id == rarity.id]
    fresh = [c for c in same if c.id not in (avoid or set())]
    return random.choice(fresh or same)


def my_pulls(db: Session, customer_id: int, card_id: int) -> list[models.CardPull]:
    return (
        db.query(models.CardPull)
        .join(models.OrderItem, models.CardPull.order_item_id == models.OrderItem.id)
        .join(models.Order, models.OrderItem.order_id == models.Order.id)
        .filter(models.Order.customer_id == customer_id, models.CardPull.card_id == card_id)
        .order_by(models.CardPull.id)
        .with_for_update()
        .all()
    )


def gift_blocked(db: Session, gift: models.Product) -> bool:
    """Pack de coleção já completada não sai mais de brinde."""
    promo = gift.promo
    return bool(promo and promo.collection_id and winner_of(db, promo.collection_id))
