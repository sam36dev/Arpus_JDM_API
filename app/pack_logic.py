import random
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from . import models


def sale_ended(product: models.Product) -> bool:
    ends = product.promo.sale_ends_at if product and product.promo else None
    return bool(ends and datetime.now(timezone.utc).replace(tzinfo=None) >= ends)


def unit_prices(db: Session, product: models.Product, qty: int) -> list[float]:
    """Preço de cada uma das próximas `qty` unidades, olhando o estoque atual."""
    ladder = db.get(models.PriceLadder, product.id) if product.id else None
    if not ladder or product.stock is None:
        return [product.price] * qty
    sold = max(0, ladder.total - product.stock)
    return [
        min(round(ladder.start_price + ladder.step * (sold + i), 2), product.price)
        for i in range(qty)
    ]


def draw_rarity(
    db: Session,
    allow_lendaria: bool = True,
    force_min_rarity: str | None = None,
    only: set[str] | None = None,
) -> models.Rarity:
    """Sorteia uma raridade com base no peso (chance) de cada uma."""
    rarities = db.query(models.Rarity).all()
    if only:
        # Pacote de uma coleção: só raridades que ela tem
        rarities = [r for r in rarities if r.id in only] or rarities
    if not allow_lendaria:
        rarities = [r for r in rarities if r.id != "lendaria"]
    if force_min_rarity:
        order = ["normal", "rara", "lendaria"]
        min_idx = order.index(force_min_rarity)
        rarities = [r for r in rarities if order.index(r.id) >= min_idx]

    if not rarities:
        rarities = [r for r in db.query(models.Rarity).all() if not only or r.id in only]
    weights = [r.chance for r in rarities]
    return random.choices(rarities, weights=weights, k=1)[0]


def draw_card(
    db: Session,
    rarity: models.Rarity,
    exclude_ids: set[int] | None = None,
    collection_id: int | None = None,
) -> models.Card | None:
    query = db.query(models.Card).filter(models.Card.rarity_id == rarity.id)
    if collection_id:
        query = query.filter(models.Card.collections.any(models.Collection.id == collection_id))
    else:
        query = query.filter(models.Card.collections.any())
        # Coleção com pack exclusivo (ex.: BATMAN) só sai no pack dela
        exclusive = db.query(models.ProductPromo.collection_id).filter(
            models.ProductPromo.collection_id.isnot(None)
        )
        query = query.filter(~models.Card.collections.any(models.Collection.id.in_(exclusive)))
    cards = query.all()
    if exclude_ids:
        cards = [c for c in cards if c.id not in exclude_ids]
    if not cards:
        return None
    return random.choice(cards)


CARD_PER_REAIS = 39.99


def is_bonus_item(product: models.Product | None) -> bool:
    """Regra antiga (só miniaturas), usada nos pedidos feitos antes da regra nova."""
    return bool(product and not product.is_pack and product.category == "miniaturas")


def bonus_card_count(value: float) -> int:
    """1 carta a cada R$ 39,99 em produtos, somando a compra toda."""
    return int((value + 0.001) // CARD_PER_REAIS) if value > 0 else 0


def open_bonus_cards(db: Session, n: int) -> list[models.Card]:
    cards = []
    for _ in range(n):
        rarity = draw_rarity(db)
        card = draw_card(db, rarity)
        if card:
            cards.append(card)
    return cards


def open_pack(db: Session, product: models.Product) -> list[models.Card]:
    """Sorteia as cartas de um pacote, respeitando pack_config (server-side, anti-fraude)."""
    config = product.pack_config
    min_cards = config.min_cards if config else 1
    max_cards = config.max_cards if config else 1
    n = random.randint(min_cards, max_cards)

    # ultra_possible/holo_guaranteed: nomes herdados do esquema antigo de 5 raridades,
    # agora representam "pode sair lendária" e "garante pelo menos 1 rara"
    allow_lendaria = config.ultra_possible if config else True
    rara_guaranteed = config.holo_guaranteed if config else False

    collection_id = product.promo.collection_id if product.promo else None
    only = None
    if collection_id:
        only = {
            r for (r,) in db.query(models.Card.rarity_id)
            .filter(models.Card.collections.any(models.Collection.id == collection_id))
            .distinct()
        }
        if not only:
            collection_id = None  # coleção vazia: melhor sortear do geral do que não dar nada

    drawn: list[models.Card] = []
    drawn_ids: set[int] = set()
    for i in range(n):
        force_min = "rara" if (rara_guaranteed and i == n - 1 and not any(
            c.rarity_id in ("rara", "lendaria") for c in drawn
        )) else None
        rarity = draw_rarity(db, allow_lendaria=allow_lendaria, force_min_rarity=force_min, only=only)
        card = draw_card(db, rarity, exclude_ids=drawn_ids, collection_id=collection_id)
        if not card:
            # Se não sobrou carta única nessa raridade, sorteio sem restrição
            card = draw_card(db, rarity, collection_id=collection_id)
        if card:
            drawn.append(card)
            drawn_ids.add(card.id)
    return drawn
