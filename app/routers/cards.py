import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models, schemas
from ..auth import get_current_admin
from ..database import get_db

router = APIRouter(prefix="/cards", tags=["cards"])

CARD_THUMB = 300  # largura da carta nas telas de admin


def card_image_url(card: models.Card, width: int = CARD_THUMB) -> str | None:
    """A foto da carta fica no banco inteira (às vezes vários MB); as telas
    que mostram muitas cartas usam este endereço, que manda a foto reduzida."""
    from .products import _version

    data = card.image
    if not data or not data.startswith("data:"):
        return data
    return f"/cards/{card.id}/image?v={_version(data)}&w={width}"


@router.get("/{card_id}/image")
def card_image(
    card_id: int,
    v: str = "",
    w: int | None = Query(None, ge=50, le=2000),
    db: Session = Depends(get_db),
):
    from .products import LONG_CACHE, _cache_put, _img_cache, _shrink, _version

    key = ("card", card_id, v, w)
    hit = _img_cache.get(key)
    if hit:
        _img_cache.move_to_end(key)
        return Response(hit[0], media_type=hit[1], headers=LONG_CACHE)

    card = db.get(models.Card, card_id)
    data = card.image if card else None
    if not data:
        raise HTTPException(404, "Foto não encontrada")
    if not data.startswith("data:"):
        return RedirectResponse(data)
    if v != _version(data):
        return RedirectResponse(card_image_url(card, w or CARD_THUMB))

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


@router.get("", response_model=list[schemas.CardOut])
def list_cards(db: Session = Depends(get_db)):
    return db.query(models.Card).all()


@router.post("", response_model=schemas.CardOut)
def create_card(
    payload: schemas.CardCreate,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    if not db.get(models.Rarity, payload.rarity_id):
        raise HTTPException(404, "Raridade não encontrada")
    card = models.Card(**payload.model_dump())
    db.add(card)
    db.commit()
    db.refresh(card)
    return card


@router.put("/{card_id}", response_model=schemas.CardOut)
def update_card(
    card_id: int,
    payload: schemas.CardCreate,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    card = db.get(models.Card, card_id)
    if not card:
        raise HTTPException(404, "Carta não encontrada")
    if not db.get(models.Rarity, payload.rarity_id):
        raise HTTPException(404, "Raridade não encontrada")
    for key, value in payload.model_dump().items():
        setattr(card, key, value)
    db.commit()
    db.refresh(card)
    return card


@router.delete("/{card_id}", status_code=204)
def delete_card(
    card_id: int,
    db: Session = Depends(get_db),
    _admin: models.AdminUser = Depends(get_current_admin),
):
    card = db.get(models.Card, card_id)
    if not card:
        raise HTTPException(404, "Carta não encontrada")
    try:
        db.delete(card)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(400, "Esta carta já foi sorteada em algum pedido e não pode ser excluída")
