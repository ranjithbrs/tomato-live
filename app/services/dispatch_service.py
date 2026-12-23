import uuid
from datetime import datetime, timedelta, timezone

import redis
from fastapi import status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.dispatch import DispatchOffer, DispatchOfferStatus
from app.models.order import OrderStatus
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.repositories.dispatch_repository import (
    count_active_pending_offers_for_rider,
    get_active_offers_for_rider,
    get_expired_pending_offers,
    get_offer_by_id,
    get_offered_rider_ids_for_order,
    get_pending_offer_for_order,
)
from app.repositories.order_repository import get_order_by_id
from app.repositories.rider_repository import get_rider_by_id
from app.schemas.dispatch import (
    AcceptOfferResponse,
    RejectOfferResponse,
    RiderOfferItem,
    RiderOffersResponse,
)
from app.services.location_service import find_nearby_online_riders
from app.services.outbox_service import enqueue_order_ready_event


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def attempt_dispatch_for_order(
    db: Session,
    redis_client: redis.Redis,
    order_id: uuid.UUID,
    now_utc: datetime | None = None,
) -> DispatchOffer | None:
    """Select the nearest eligible rider and create a 30-second PENDING offer."""
    current_time = now_utc or datetime.now(timezone.utc)
    settings = get_settings()

    order = get_order_by_id(db, order_id, for_update=True)
    if (
        order is None
        or order.status != OrderStatus.READY
        or order.assigned_rider_id is not None
    ):
        return None

    existing_pending = get_pending_offer_for_order(db, order.id)
    if existing_pending is not None:
        if _ensure_utc(existing_pending.expires_at) > current_time:
            return None
        existing_pending.status = DispatchOfferStatus.EXPIRED
        db.flush()

    nearby_candidates = find_nearby_online_riders(
        redis_client=redis_client,
        lat=order.restaurant.lat,
        lng=order.restaurant.lng,
        radius_km=settings.dispatch_radius_km,
        count=200,
    )
    if not nearby_candidates:
        return None

    already_offered = get_offered_rider_ids_for_order(db, order.id)

    for candidate_rider_id, _distance_km in nearby_candidates:
        if candidate_rider_id in already_offered:
            continue

        rider = get_rider_by_id(db, candidate_rider_id, for_update=True)
        if rider is None or not rider.is_online:
            continue
        pending_count = count_active_pending_offers_for_rider(
            db, rider.id, current_time
        )
        if rider.active_orders_count + pending_count >= rider.capacity:
            continue

        offer = DispatchOffer(
            order_id=order.id,
            rider_id=rider.id,
            status=DispatchOfferStatus.PENDING,
            expires_at=current_time + timedelta(seconds=settings.offer_expiry_seconds),
        )
        db.add(offer)
        try:
            db.commit()
            db.refresh(offer)
            return offer
        except IntegrityError:
            # Another worker concurrently created a pending or accepted offer.
            db.rollback()
            return None

    return None


def expire_stale_offers(
    db: Session,
    now_utc: datetime | None = None,
) -> int:
    """Expire timed-out PENDING offers and re-enqueue unassigned READY orders."""
    current_time = now_utc or datetime.now(timezone.utc)
    expired_offers = get_expired_pending_offers(db, current_time)
    if not expired_offers:
        return 0

    for offer in expired_offers:
        offer.status = DispatchOfferStatus.EXPIRED
        order = get_order_by_id(db, offer.order_id, for_update=True)
        if (
            order is not None
            and order.status == OrderStatus.READY
            and order.assigned_rider_id is None
        ):
            enqueue_order_ready_event(db, order, order.restaurant)

    db.commit()
    return len(expired_offers)


def list_rider_offers(
    db: Session,
    rider_id: uuid.UUID,
    current_user: User,
    now_utc: datetime | None = None,
) -> RiderOffersResponse:
    """Return active non-expired offers for the authenticated rider."""
    rider = get_rider_by_id(db, rider_id)
    if rider is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message="Rider was not found.",
        )

    if current_user.role != UserRole.ADMIN and rider.user_id != current_user.id:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You do not have permission to view this rider's offers.",
        )

    current_time = now_utc or datetime.now(timezone.utc)
    offers = get_active_offers_for_rider(db, rider.id, current_time)
    return RiderOffersResponse(
        offers=[
            RiderOfferItem(offer_id=str(offer.id), order_id=str(offer.order_id))
            for offer in offers
        ]
    )


def accept_offer(
    db: Session,
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    current_user: User,
    now_utc: datetime | None = None,
) -> AcceptOfferResponse:
    """Atomically accept an offer, reserve rider capacity, and assign the order."""
    rider_lookup = get_rider_by_id(db, rider_id)
    if rider_lookup is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message="Rider was not found.",
        )

    if current_user.role != UserRole.ADMIN and rider_lookup.user_id != current_user.id:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You do not have permission to accept offers for this rider.",
        )

    offer_lookup = get_offer_by_id(db, offer_id)
    if offer_lookup is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="OFFER_NOT_FOUND",
            message="Dispatch offer was not found.",
        )

    if offer_lookup.rider_id != rider_id:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="This offer does not belong to the specified rider.",
        )

    current_time = now_utc or datetime.now(timezone.utc)

    # Consistent lock order: Order -> Rider -> DispatchOffer prevents deadlocks.
    order = get_order_by_id(db, offer_lookup.order_id, for_update=True)
    rider = get_rider_by_id(db, rider_id, for_update=True)
    offer = get_offer_by_id(db, offer_id, for_update=True)

    if order is None or rider is None or offer is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="OFFER_NOT_FOUND",
            message="Dispatch offer or associated order was not found.",
        )

    if offer.status == DispatchOfferStatus.EXPIRED or (
        offer.status == DispatchOfferStatus.PENDING
        and current_time > _ensure_utc(offer.expires_at)
    ):
        if offer.status == DispatchOfferStatus.PENDING:
            offer.status = DispatchOfferStatus.EXPIRED
            if order.status == OrderStatus.READY and order.assigned_rider_id is None:
                enqueue_order_ready_event(db, order, order.restaurant)
            db.commit()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="OFFER_EXPIRED",
            message="Dispatch offer has expired.",
        )

    if offer.status != DispatchOfferStatus.PENDING:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="OFFER_NOT_PENDING",
            message=f"Offer cannot be accepted in status {offer.status.value}.",
        )

    if order.status != OrderStatus.READY or order.assigned_rider_id is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="ORDER_ALREADY_ASSIGNED",
            message="Order is no longer available for rider assignment.",
        )

    # Atomic conditional UPDATE guarantees capacity is never exceeded even under race conditions.
    cap_update = db.execute(
        update(Rider)
        .where(Rider.id == rider.id, Rider.active_orders_count < Rider.capacity)
        .values(active_orders_count=Rider.active_orders_count + 1)
    )
    if cap_update.rowcount != 1:
        db.rollback()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="RIDER_CAPACITY_FULL",
            message="Rider has reached maximum delivery capacity.",
        )

    offer.status = DispatchOfferStatus.ACCEPTED
    offer.responded_at = current_time
    order.assigned_rider_id = rider.id

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="ORDER_ALREADY_ASSIGNED",
            message="Order was concurrently assigned to another rider.",
        ) from exc

    db.expire(rider)
    return AcceptOfferResponse(
        offer_id=offer.id,
        order_id=order.id,
        rider_id=rider.id,
        status=offer.status,
    )


def reject_offer(
    db: Session,
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    current_user: User,
    now_utc: datetime | None = None,
) -> RejectOfferResponse:
    """Decline a PENDING offer and enqueue re-dispatch for the order."""
    rider = get_rider_by_id(db, rider_id)
    if rider is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message="Rider was not found.",
        )
    if current_user.role != UserRole.ADMIN and rider.user_id != current_user.id:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="You do not have permission to reject offers for this rider.",
        )

    offer = get_offer_by_id(db, offer_id, for_update=True)
    if offer is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="OFFER_NOT_FOUND",
            message="Dispatch offer was not found.",
        )
    if offer.rider_id != rider_id:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="This offer does not belong to the specified rider.",
        )
    if offer.status != DispatchOfferStatus.PENDING:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="OFFER_NOT_PENDING",
            message=f"Offer cannot be rejected in status {offer.status.value}.",
        )

    current_time = now_utc or datetime.now(timezone.utc)
    offer.status = DispatchOfferStatus.REJECTED
    offer.responded_at = current_time

    order = get_order_by_id(db, offer.order_id, for_update=True)
    if (
        order is not None
        and order.status == OrderStatus.READY
        and order.assigned_rider_id is None
    ):
        enqueue_order_ready_event(db, order, order.restaurant)

    db.commit()
    return RejectOfferResponse(
        offer_id=offer.id,
        order_id=offer.order_id,
        rider_id=rider_id,
        status=offer.status,
    )
