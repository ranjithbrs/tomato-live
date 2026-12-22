import uuid

import redis
from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.core.redis import get_redis_client
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.repositories.order_repository import get_order_by_id
from app.schemas.dispatch import (
    AcceptOfferResponse,
    RejectOfferResponse,
    RiderOffersResponse,
)
from app.schemas.rider import (
    RiderCreateRequest,
    RiderLocationResponse,
    RiderLocationUpdateRequest,
    RiderResponse,
)
from app.services.dispatch_service import accept_offer, list_rider_offers, reject_offer
from app.services.rider_service import (
    get_own_rider_profile,
    record_rider_location,
    register_rider_profile,
)
from app.services.tracking_service import (
    publish_order_tracking_event,
    publish_rider_tracking_updates,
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
    result = record_rider_location(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        current_user=current_user,
        payload=payload,
    )
    publish_rider_tracking_updates(
        db=db,
        redis_client=redis_client,
        rider_id=rider_id,
        new_lat=payload.lat,
        new_lng=payload.lng,
    )
    return result


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
def get_rider_offers_endpoint(
    rider_id: uuid.UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> RiderOffersResponse:
    """Return active non-expired dispatch offers for this rider."""
    return list_rider_offers(db, rider_id, current_user)


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=AcceptOfferResponse,
)
def accept_rider_offer_endpoint(
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> AcceptOfferResponse:
    """Atomically accept a pending delivery offer and reserve rider capacity."""
    result = accept_offer(db, rider_id, offer_id, current_user)
    order = get_order_by_id(db, result.order_id)
    if order is not None:
        publish_order_tracking_event(
            redis_client, order, event_type="rider_assigned"
        )
    return result


@router.post(
    "/{rider_id}/offers/{offer_id}/reject",
    response_model=RejectOfferResponse,
)
def reject_rider_offer_endpoint(
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    current_user: User = Depends(require_roles(UserRole.RIDER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> RejectOfferResponse:
    """Decline a pending delivery offer so dispatch can try another rider."""
    return reject_offer(db, rider_id, offer_id, current_user)
