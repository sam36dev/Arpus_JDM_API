from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload, selectinload

from .. import models
from ..auth import get_current_admin
from ..database import get_db

router = APIRouter(prefix="/admin/purchases", tags=["purchases"])

RECENT_LIMIT = 200

# Compra de verdade: paga, ou zerada por cupom. Presentes e bônus ficam de fora.
IS_PURCHASE = and_(
    models.Order.status.in_(["pago", "pendente"]),
    or_(models.Order.total > 0, models.Order.attributed_value.isnot(None)),
)


def _to_send_ids(db: Session):
    """Pedidos pagos com item físico que ainda não foram marcados como enviados."""
    physical = (
        db.query(models.OrderItem.order_id)
        .join(models.Product, models.Product.id == models.OrderItem.product_id)
        .filter(models.Product.is_pack.isnot(True))
    )
    sent = db.query(models.OrderDelivery.order_id).filter(models.OrderDelivery.sent_at.isnot(None))
    return db.query(models.Order.id).filter(
        IS_PURCHASE,
        models.Order.status == "pago",
        models.Order.id.in_(physical),
        models.Order.id.notin_(sent),
    )


@router.get("/count")
def count_to_send(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    return {"count": _to_send_ids(db).count()}


@router.get("")
def list_purchases(db: Session = Depends(get_db), _admin=Depends(get_current_admin)):
    to_send = {row.id for row in _to_send_ids(db)}
    recent = [
        row.id for row in db.query(models.Order.id)
        .filter(IS_PURCHASE).order_by(models.Order.id.desc()).limit(RECENT_LIMIT)
    ]
    ids = to_send.union(recent)
    orders = (
        db.query(models.Order)
        .options(joinedload(models.Order.customer), selectinload(models.Order.items))
        .filter(models.Order.id.in_(ids))
        .order_by(models.Order.id.desc())
        .all()
    )
    deliveries = {
        d.order_id: d
        for d in db.query(models.OrderDelivery).filter(models.OrderDelivery.order_id.in_(ids))
    }
    # Só as colunas necessárias: as fotos dos produtos pesam megabytes
    products = {
        p.id: p for p in db.query(models.Product.id, models.Product.name, models.Product.is_pack)
    }

    result = []
    for o in orders:
        c = o.customer
        d = deliveries.get(o.id)
        items = [
            {
                "name": products[i.product_id].name if i.product_id in products else f"#{i.product_id}",
                "is_pack": bool(products[i.product_id].is_pack) if i.product_id in products else False,
                "quantity": i.quantity,
                "unit_price": i.unit_price,
            }
            for i in o.items
        ]
        result.append({
            "id": o.id,
            "created_at": o.created_at,
            "total": o.total,
            "items": items,
            "physical": any(not i["is_pack"] for i in items),
            "to_send": o.id in to_send,
            "delivery_method": d.method if d else None,
            "delivery_price": d.price if d else None,
            "sent_at": d.sent_at if d else None,
            "customer": {
                "name": f"{c.name} {c.last_name or ''}".strip(),
                "email": c.email,
                "phone": c.phone,
                "cep": c.address_cep,
                "street": c.address_street,
                "number": c.address_number,
                "complement": c.address_complement,
                "neighborhood": c.address_neighborhood,
                "city": c.address_city,
                "state": c.address_state,
            } if c else None,
        })
    return result


class SentUpdate(BaseModel):
    sent: bool


@router.put("/{order_id}/sent")
def set_sent(
    order_id: int,
    payload: SentUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(get_current_admin),
):
    order = db.get(models.Order, order_id)
    if not order or order.status != "pago":
        raise HTTPException(404, "Compra paga não encontrada")
    delivery = db.get(models.OrderDelivery, order_id)
    if not delivery:
        delivery = models.OrderDelivery(order_id=order_id)
        db.add(delivery)
    delivery.sent_at = datetime.utcnow() if payload.sent else None
    db.commit()
    return {"ok": True, "sent_at": delivery.sent_at}
