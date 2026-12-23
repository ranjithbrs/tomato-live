import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.dispatch import DispatchOffer, DispatchOfferStatus
from app.models.outbox import OutboxEvent, OutboxStatus


def get_offer_by_id(
    db: Session,
    offer_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> DispatchOffer | None:
    """Fetch a dispatch offer by ID."""
    stmt = select(DispatchOffer).where(DispatchOffer.id == offer_id)
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def get_active_offers_for_rider(
    db: Session,
    rider_id: uuid.UUID,
    now_utc: datetime,
) -> list[DispatchOffer]:
    """Return unexpired PENDING offers for a rider."""
    stmt = (
        select(DispatchOffer)
        .where(
            DispatchOffer.rider_id == rider_id,
            DispatchOffer.status == DispatchOfferStatus.PENDING,
            DispatchOffer.expires_at > now_utc,
        )
        .order_by(DispatchOffer.created_at.asc())
    )
    return list(db.scalars(stmt).all())


def get_pending_offer_for_order(
    db: Session,
    order_id: uuid.UUID,
) -> DispatchOffer | None:
    """Fetch the current PENDING offer for an order, if any."""
    stmt = select(DispatchOffer).where(
        DispatchOffer.order_id == order_id,
        DispatchOffer.status == DispatchOfferStatus.PENDING,
    )
    return db.scalar(stmt)


def get_offered_rider_ids_for_order(
    db: Session,
    order_id: uuid.UUID,
) -> set[uuid.UUID]:
    """Return rider IDs that already received an offer for this order."""
    stmt = select(DispatchOffer.rider_id).where(DispatchOffer.order_id == order_id)
    return set(db.scalars(stmt).all())


def count_active_pending_offers_for_rider(
    db: Session,
    rider_id: uuid.UUID,
    now_utc: datetime,
) -> int:
    """Count unexpired PENDING offers currently held by a rider."""
    stmt = select(func.count(DispatchOffer.id)).where(
        DispatchOffer.rider_id == rider_id,
        DispatchOffer.status == DispatchOfferStatus.PENDING,
        DispatchOffer.expires_at > now_utc,
    )
    return int(db.scalar(stmt) or 0)


def get_expired_pending_offers(
    db: Session,
    now_utc: datetime,
    *,
    limit: int = 100,
) -> list[DispatchOffer]:
    """Fetch PENDING offers whose 30-second deadline has elapsed."""
    stmt = (
        select(DispatchOffer)
        .where(
            DispatchOffer.status == DispatchOfferStatus.PENDING,
            DispatchOffer.expires_at <= now_utc,
        )
        .order_by(DispatchOffer.expires_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list(db.scalars(stmt).all())


def get_pending_outbox_events(
    db: Session,
    *,
    limit: int = 100,
) -> list[OutboxEvent]:
    """Fetch unpublished outbox rows while skipping rows locked by another worker."""
    stmt = (
        select(OutboxEvent)
        .where(OutboxEvent.status == OutboxStatus.PENDING)
        .order_by(OutboxEvent.created_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list(db.scalars(stmt).all())
