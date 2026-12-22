import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models.idempotency import IdempotencyRecord
from app.models.order import Order


def get_order_by_id(
    db: Session,
    order_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Order | None:
    """Fetch an order with its items, restaurant, and status history."""
    stmt = (
        select(Order)
        .options(
            joinedload(Order.items),
            joinedload(Order.status_history),
            joinedload(Order.restaurant),
            joinedload(Order.assigned_rider),
        )
        .where(Order.id == order_id)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalars(stmt).unique().first()


def get_idempotency_record(
    db: Session,
    user_id: uuid.UUID,
    operation: str,
    idempotency_key: str,
) -> IdempotencyRecord | None:
    """Look up a previously stored idempotency record."""
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.user_id == user_id,
        IdempotencyRecord.operation == operation,
        IdempotencyRecord.idempotency_key == idempotency_key,
    )
    return db.scalar(stmt)
