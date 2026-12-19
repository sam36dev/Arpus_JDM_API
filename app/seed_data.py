import re

from sqlalchemy.orm import Session

from .models import Card, Rarity

RARITIES = [
    {"id": "normal", "label": "Normal", "color": "#8a8a9a", "chance": 0.70},
    {"id": "rara", "label": "Rara", "color": "#c060ff", "chance": 0.20},
    {"id": "lendaria", "label": "Lendária", "color": "#c8a44a", "chance": 0.10},
]

CARDS = [
    ("Honda EK9 Civic Type R", "normal"),
    ("Toyota AE86 Trueno", "normal"),
    ("Mazda RX-7 FD3S", "normal"),
    ("Nissan Skyline R34", "normal"),
    ("Toyota Supra MK4", "normal"),
    ("Mitsubishi Lancer Evo VI", "rara"),
    ("Subaru Impreza WRX STI 22B", "rara"),
    ("Nissan Skyline GT-R R34 Nismo", "lendaria"),
    ("Toyota Supra MK4 Top Secret", "lendaria"),
]


def seed_initial_data(db: Session) -> None:
    """Popula raridades e cartas iniciais, se ainda não existirem. Idempotente —
    seguro de chamar a cada boot (ex: primeiro deploy em banco vazio)."""
    if db.query(Rarity).count() == 0:
        for r in RARITIES:
            db.add(Rarity(**r))
        db.commit()

    if db.query(Card).count() == 0:
        for name, rarity_id in CARDS:
            db.add(Card(name=name, rarity_id=rarity_id))
        db.commit()


BATMAN_PACK_FLAG = "pack-batman-2026-12"


def seed_batman_pack(db: Session) -> None:
    """Pack Batman: 1 carta da coleção BATMAN, R$ 14,99, à venda até 15/02/2027.
    Quem compra um Batmóvel ganha um, mesmo depois dessa data. Roda uma vez só: depois, vale o que o admin mudar."""
    from datetime import datetime

    from sqlalchemy import func, or_

    from .models import Collection, PackConfig, Product, ProductPromo, SeedFlag

    if db.get(SeedFlag, BATMAN_PACK_FLAG):
        return
    collection = db.query(Collection).filter(func.lower(func.trim(Collection.name)) == "batman").first()
    if not collection:
        return  # tenta de novo no próximo boot

    # Mesma marca dos outros pacotes, para não criar um filtro novo na loja
    other = db.query(Product).filter(Product.is_pack.is_(True), Product.brand.isnot(None)).order_by(Product.id).first()
    pack = Product(
        name="Pack Batman",
        brand=other.brand if other else "ARPUS JDM Cards",
        category="pacotes",
        price=14.99,
        description="1 carta aleatória da coleção BATMAN. Edição limitada: à venda até 15/02/2027.",
        image=collection.image,
        images=[collection.image] if collection.image else [],
        is_pack=True,
        badge="NOVO",
        badge_color="gold",
    )
    db.add(pack)
    db.flush()
    db.add(PackConfig(product_id=pack.id, min_cards=1, max_cards=1, holo_guaranteed=False, ultra_possible=True))
    # 15/02/2027 23:59 em Brasília
    db.add(ProductPromo(product_id=pack.id, collection_id=collection.id, sale_ends_at=datetime(2027, 2, 16, 2, 59, 59)))

    batmobiles = db.query(Product).filter(
        Product.is_pack.isnot(True),
        or_(func.lower(Product.name).like("%batmobile%"), func.lower(Product.name).like("%batm_vel%")),
    )
    for product in batmobiles:
        promo = db.get(ProductPromo, product.id) or ProductPromo(product_id=product.id)
        promo.gift_pack_id = pack.id
        db.add(promo)

    db.add(SeedFlag(name=BATMAN_PACK_FLAG))
    db.commit()


_BATMOBILE = re.compile(r"batm(obile|[oó]vel)", re.IGNORECASE)


def is_batmobile(name: str | None) -> bool:
    return bool(name and _BATMOBILE.search(name))


def batman_pack_id(db: Session) -> int | None:
    """O pacote de cartas da coleção BATMAN (o que dá de brinde nos Batmóveis)."""
    from sqlalchemy import func

    from .models import Collection, Product, ProductPromo

    row = (
        db.query(Product.id)
        .join(ProductPromo, ProductPromo.product_id == Product.id)
        .join(Collection, Collection.id == ProductPromo.collection_id)
        .filter(Product.is_pack.is_(True), func.lower(func.trim(Collection.name)) == "batman")
        .order_by(Product.id)
        .first()
    )
    return row[0] if row else None


def seed_batmobile_gifts(db: Session) -> None:
    """Todo Batmóvel dá 1 Pack Batman. Roda a cada boot e só preenche quem está sem brinde."""
    from .models import Product, ProductPromo

    pack_id = batman_pack_id(db)
    if not pack_id:
        return
    changed = False
    for product in db.query(Product).filter(Product.is_pack.isnot(True)).all():
        if not is_batmobile(product.name):
            continue
        promo = db.get(ProductPromo, product.id)
        if promo and promo.gift_pack_id:
            continue
        promo = promo or ProductPromo(product_id=product.id)
        promo.gift_pack_id = pack_id
        db.add(promo)
        changed = True
    if changed:
        db.commit()


BATMAN_LADDER_FLAG = "pack-batman-lote-30"


def seed_batman_ladder(db: Session) -> None:
    """Lote de 30 Pack Batman: o 1º sai por R$ 0,99 e cada um seguinte custa
    R$ 1,00 a mais, até R$ 14,99. Roda uma vez só."""
    from .models import PriceLadder, Product, SeedFlag

    if db.get(SeedFlag, BATMAN_LADDER_FLAG):
        return
    pack = db.query(Product).filter(Product.name == "Pack Batman", Product.is_pack.is_(True)).order_by(Product.id).first()
    if not pack:
        return  # tenta de novo no próximo boot
    if pack.stock is None:
        pack.stock = 30
    db.merge(PriceLadder(product_id=pack.id, start_price=0.99, step=1.0, total=30))
    db.add(SeedFlag(name=BATMAN_LADDER_FLAG))
    db.commit()
