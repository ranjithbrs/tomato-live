import uuid
from datetime import datetime, timezone

import redis
from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.repositories.rider_repository import (
    create_rider,
    get_rider_by_id,
    get_rider_by_user_id,
)
from app.schemas.rider import (
    RiderCreateRequest,
    RiderLocationResponse,
    RiderLocationUpdateRequest,
)
from app.services.location_service import update_rider_location


def register_rider_profile(
    db: Session,
    user: User,
    payload: RiderCreateRequest,
) -> Rider:
    """Create a rider profile for an authenticated RIDER user."""
    existing = get_rider_by_user_id(db, user.id)
    if existing is not None:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="RIDER_ALREADY_EXISTS",
            message="A rider profile already exists for this user.",
        )

    rider = Rider(user_id=user.id, capacity=payload.capacity)
    return create_rider(db, rider)


def get_own_rider_profile(db: Session, user: User) -> Rider:
    """Return the rider profile belonging to the authenticated user."""
    rider = get_rider_by_user_id(db, user.id)
    if rider is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RIDER_NOT_FOUND",
            message="Rider profile was not found.",
        )
    return rider


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def record_rider_location(
    db: Session,
    redis_client: redis.Redis,
    rider_id: uuid.UUID,
    current_user: User,
    payload: RiderLocationUpdateRequest,
) -> RiderLocationResponse:
    """Ingest a rider GPS ping into Redis GEO with throttled DB last_seen_at sync."""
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
            message="You do not have permission to update this rider's location.",
        )

    now_utc = datetime.now(timezone.utc)
    update_rider_location(
        redis_client=redis_client,
        rider_id=rider.id,
        lat=payload.lat,
        lng=payload.lng,
        now_utc=now_utc,
    )

    settings = get_settings()
    should_sync_db = (
        not rider.is_online
        or rider.last_seen_at is None
        or (now_utc - _ensure_utc(rider.last_seen_at)).total_seconds()
        >= settings.rider_db_sync_interval_seconds
    )
    if should_sync_db:
        rider.is_online = True
        rider.last_seen_at = now_utc
        db.commit()

    return RiderLocationResponse(
        rider_id=rider.id,
        lat=payload.lat,
        lng=payload.lng,
        is_online=True,
        last_seen_at=now_utc,
    )
