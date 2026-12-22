import uuid

import redis
from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.core.redis import get_redis_client
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.rider import (
    RiderCreateRequest,
    RiderLocationResponse,
    RiderLocationUpdateRequest,
    RiderResponse,
)
from app.services.rider_service import (
    get_own_rider_profile,
    record_rider_location,
    register_rider_profile,
)

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RiderResponse,
)
def create_rider_endpoint(
    payload: RiderCreateRequest,
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
) -> Rider:
    """Create a rider profile for the authenticated rider user."""
    return register_rider_profile(db, current_user, payload)


@router.get("/me", response_model=RiderResponse)
def get_my_rider_profile_endpoint(
    current_user: User = Depends(require_roles(UserRole.RIDER)),
    db: Session = Depends(get_db),
) -> Rider:
    """Return the authenticated rider's profile."""
    return get_own_rider_profile(db, current_user)


@router.post("/{rider_id}/location", response_model=RiderLocationResponse)
def update_rider_location_endpoint(
    rider_id: uuid.UUID,
    payload: RiderLocationUpdateRequest,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> RiderLocationResponse:
    """Update a rider's latest GPS coordinates in Redis GEO and refresh online TTL."""
    return record_rider_location(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        current_user=current_user,
        payload=payload,
    )
