import base64
import binascii
import hashlib
import io
import re
from collections import OrderedDict
from datetime import timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session, selectinload

from .. import models, schemas
from ..auth import get_current_admin
from ..database import get_db
from ..pack_logic import sale_ended, unit_prices
from ..seed_data import batman_pack_id, is_batmobile
from .payments import release_expired_charges

router = APIRouter(prefix="/products", tags=["products"])


# ── Fotos ────────────────────────────────────────────────────────────────────
# As fotos ficam no banco como data URL (base64). Mandar todas na lista de
# produtos deixava a loja com dezenas de MB para baixar; agora a lista leva só
# o endereço de cada foto, e o navegador baixa (e guarda) uma por uma.

CARD_WIDTH = 600    # foto do card na lista
PAGE_WIDTH = 1200   # fotos da página do produto
IMG_REF = re.compile(r"/products/(\d+)/images/(\d+)\?v=([0-9a-f]+)")
CACHE_BUDGET = 64 * 1024 * 1024
_img_cache: OrderedDict = OrderedDict()
_img_cache_size = 0
LONG_CACHE = {"Cache-Control": "public, max-age=31536000, immutable"}


def _photos(p) -> list[str]:
    return [x for x in (p.images or []) if x] or ([p.image] if p.image else [])


def _version(data: str) -> str:
    return hashlib.md5(data.encode()).hexdigest()[:12]


def _photo_url(product_id: int, idx: int, data: str, width: int) -> str:
    if not data.startswith("data:"):
        return data  # link externo: fica como está
    return f"/products/{product_id}/images/{idx}?v={_version(data)}&w={width}"


def _resolve_photo(db: Session, ref: str | None) -> str | None:
    """Endereço de foto nossa (vindo do formulário do admin) volta a ser a foto
    guardada. Endereço velho, de uma foto que já mudou, é descartado."""
    if not ref:
        return ref
    m = IMG_REF.search(ref)
    if not m or ref.startswith("data:"):
        return ref
    owner = db.get(models.Product, int(m.group(1)))
    photos = _photos(owner) if owner else []
    idx = int(m.group(2))
    if idx < len(photos) and _version(photos[idx]) == m.group(3):
        return photos[idx]
    return None


def _shrink(raw: bytes, mime: str, width: int) -> tuple[bytes, str]:
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(raw))
        if img.width <= width and len(raw) < 300_000:
            return raw, mime
        img.thumbnail((width, width * 4))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "transparency" in img.info else "RGB")
        out = io.BytesIO()
        img.save(out, "WEBP", quality=82, method=4)
        return out.getvalue(), "image/webp"
    except Exception:
        return raw, mime


def _cache_put(key, value) -> None:
    global _img_cache_size
    _img_cache[key] = value
    _img_cache_size += len(value[0])
    while _img_cache_size > CACHE_BUDGET and len(_img_cache) > 1:
        _, old = _img_cache.popitem(last=False)
        _img_cache_size -= len(old[0])


def _to_out(p: models.Product, ladders: dict | None = None) -> dict:
    promo = p.promo
    photos = _photos(p)
    ladder = (ladders or {}).get(p.id)
    next_price = None
    if ladder and p.stock is not None:
        sold = max(0, ladder.total - p.stock)
        next_price = min(round(ladder.start_price + ladder.step * sold, 2), p.price)
    return {
        "ladder": (
            {"start_price": ladder.start_price, "step": ladder.step, "total": ladder.total}
            if ladder else None
        ),
        "next_price": next_price,
        "collection_id": promo.collection_id if promo else None,
        "collection_name": promo.collection.name if promo and promo.collection else None,
        "sale_ends_at": promo.sale_ends_at if promo else None,
        "sale_ended": sale_ended(p),
        "gift_pack_id": promo.gift_pack_id if promo else None,
        "gift_pack_name": promo.gift_pack.name if promo and promo.gift_pack else None,
        "id": p.id,
        "name": p.name,
        "brand": p.brand,
        "category": p.category,
        "price": p.price,
        "original_price": p.original_price,
        "badge": p.badge,
        "badge_color": p.badge_color,
        "rating": p.rating,
        "reviews": p.reviews,
        "description": p.description,
        "specs": p.specs or [],
        "image": _photo_url(p.id, 0, photos[0], CARD_WIDTH) if photos else None,
        "images": [_photo_url(p.id, i, d, PAGE_WIDTH) for i, d in enumerate(photos)],
        "miniature_type": p.miniature_type,
        "is_pack": p.is_pack,
        "stock": p.stock,
        "created_at": p.created_at,
        "bonus_card": {
            "enabled": p.bonus_card_enabled,
            "rarity": p.bonus_card_rarity or "random",
        },
        "pack_config": (
            {
                "min_cards": p.pack_config.min_cards,
                "max_cards": p.pack_config.max_cards,
                "holo_guaranteed": p.pack_config.holo_guaranteed,
                "ultra_possible": p.pack_config.ultra_possible,
            }
            if p.pack_config
            else None
        ),
    }


@router.get("", response_model=list[schemas.ProductOut])
def list_products(
    background: BackgroundTasks,
    category: str | None = None,
    db: Session = Depends(get_db),
):
    background.add_task(release_expired_charges)
    query = db.query(models.Product).options(
        selectinload(models.Product.pack_config),
        selectinload(models.Product.promo).selectinload(models.ProductPromo.collection),
        selectinload(models.Product.promo).selectinload(models.ProductPromo.gift_pack).load_only(models.Product.name),
    )
    if category:
        query = query.filter(models.Product.category == category)
    ladders = {x.product_id: x for x in db.query(models.PriceLadder)}
    return [_to_out(p, ladders) for p in query.all()]


@router.get("/{product_id}/images/{idx}")
def product_image(
    product_id: int,
    idx: int,
    v: str = "",
    w: int | None = Query(None, ge=50, le=2000),
    db: Session = Depends(get_db),
):
    key = (product_id, idx, v, w)
    hit = _img_cache.get(key)
    if hit:
        _img_cache.move_to_end(key)
        return Response(hit[0], media_type=hit[1], headers=LONG_CACHE)

    p = db.get(models.Product, product_id)
    photos = _photos(p) if p else []
    if idx < 0 or idx >= len(photos):
        raise HTTPException(404, "Foto não encontrada")
    data = photos[idx]
    if not data.startswith("data:"):
        return RedirectResponse(data)
    if v != _version(data):
        # Foto trocada depois que a página carregou: manda para a atual
        return RedirectResponse(_photo_url(product_id, idx, data, w or PAGE_WIDTH))

    head, _, b64 = data.partition(",")
    mime = head[5:].split(";")[0] or "image/jpeg"
    try:
        raw = base64.b64decode(b64) if ";base64" in head else b64.encode()
    except (binascii.Error, ValueError):
        raise HTTPException(404, "Foto inválida")
    if w:
        raw, mime = _shrink(raw, mime, w)
    _cache_put(key, (raw, mime))
    return Response(raw, media_type=mime, headers=LONG_CACHE)


@router.get("/{product_id}", response_model=schemas.ProductOut)
def get_product(product_id: int, db: Session = Depends(get_db)):
    p = db.get(models.Product, product_id)
    if not p:
        raise HTTPException(404, "Produto não encontrado")
    return _to_out(p, {p.id: db.get(models.PriceLadder, p.id)})


PROMO_FIELDS = {"collection_id", "sale_ends_at", "gift_pack_id"}


def _save_promo(db: Session, product: models.Product, payload: schemas.ProductCreate) -> None:
    collection_id = payload.collection_id if payload.is_pack else None
    gift_pack_id = payload.gift_pack_id if not payload.is_pack else None
    if not payload.is_pack and not gift_pack_id and is_batmobile(payload.name):
        gift_pack_id = batman_pack_id(db)  # todo Batmóvel dá 1 Pack Batman
    ends = payload.sale_ends_at
    if ends and ends.tzinfo:
        ends = ends.astimezone(timezone.utc).replace(tzinfo=None)
    if collection_id and not db.get(models.Collection, collection_id):
        raise HTTPException(400, "Coleção não encontrada")
    if gift_pack_id:
        gift = db.get(models.Product, gift_pack_id)
        if not gift or not gift.is_pack:
            raise HTTPException(400, "O brinde precisa ser um pacote de cartas")

    if not (collection_id or ends or gift_pack_id):
        if product.promo:
            db.delete(product.promo)
        return
    promo = product.promo or models.ProductPromo(product_id=product.id)
    promo.collection_id = collection_id
    promo.sale_ends_at = ends
    promo.gift_pack_id = gift_pack_id
    db.add(promo)


@router.post("", response_model=schemas.ProductOut)
def create_product(
    payload: schemas.ProductCreate,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    data = payload.model_dump(exclude={"bonus_card", "pack_config", "specs"} | PROMO_FIELDS)
    data["images"] = [x for x in (_resolve_photo(db, i) for i in data.get("images") or []) if x]
    data["image"] = data["images"][0] if data["images"] else _resolve_photo(db, data.get("image"))
    product = models.Product(
        **data,
        specs=[s.model_dump() for s in payload.specs],
        bonus_card_enabled=payload.bonus_card.enabled,
        bonus_card_rarity=payload.bonus_card.rarity,
    )
    db.add(product)
    db.flush()

    if payload.is_pack and payload.pack_config:
        db.add(models.PackConfig(product_id=product.id, **payload.pack_config.model_dump()))
    _save_promo(db, product, payload)

    db.commit()
    db.refresh(product)
    return _to_out(product, {product.id: db.get(models.PriceLadder, product.id)})


@router.put("/{product_id}", response_model=schemas.ProductOut)
def update_product(
    product_id: int,
    payload: schemas.ProductCreate,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    product = db.get(models.Product, product_id)
    if not product:
        raise HTTPException(404, "Produto não encontrado")

    data = payload.model_dump(exclude={"bonus_card", "pack_config", "specs"} | PROMO_FIELDS)
    data["images"] = [x for x in (_resolve_photo(db, i) for i in data.get("images") or []) if x]
    data["image"] = data["images"][0] if data["images"] else _resolve_photo(db, data.get("image"))
    for key, value in data.items():
        setattr(product, key, value)
    product.specs = [s.model_dump() for s in payload.specs]
    product.bonus_card_enabled = payload.bonus_card.enabled
    product.bonus_card_rarity = payload.bonus_card.rarity

    if payload.is_pack and payload.pack_config:
        if product.pack_config:
            for key, value in payload.pack_config.model_dump().items():
                setattr(product.pack_config, key, value)
        else:
            db.add(models.PackConfig(product_id=product.id, **payload.pack_config.model_dump()))
    elif product.pack_config:
        db.delete(product.pack_config)
    if payload.gift_pack_id == product.id:
        raise HTTPException(400, "O produto não pode dar ele mesmo de brinde")
    _save_promo(db, product, payload)

    db.commit()
    db.refresh(product)
    return _to_out(product, {product.id: db.get(models.PriceLadder, product.id)})


@router.delete("/{product_id}")
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    product = db.get(models.Product, product_id)
    if not product:
        raise HTTPException(404, "Produto não encontrado")
    ladder = db.get(models.PriceLadder, product_id)
    if ladder:
        db.delete(ladder)
    # Quem dava este pacote de brinde para de dar
    db.query(models.ProductPromo).filter(models.ProductPromo.gift_pack_id == product_id).update(
        {"gift_pack_id": None}, synchronize_session=False
    )
    db.delete(product)
    db.commit()
    return {"ok": True}
