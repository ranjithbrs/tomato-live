import uuid
from datetime import datetime, timezone

import bcrypt
import redis
from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import create_access_token
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.schemas.eval import (
    EvalActorsRequest,
    EvalActorsResponse,
    EvalActorToken,
    EvalRiderActor,
)
from app.services.location_service import update_rider_location


def create_eval_actors(
    db: Session,
    redis_client: redis.Redis,
    payload: EvalActorsRequest,
) -> EvalActorsResponse:
    """Create evaluation customers, restaurants, and online riders near a coordinate."""
    settings = get_settings()
    if not settings.enable_eval_endpoints:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="EVAL_DISABLED",
            message="Evaluation endpoints are disabled.",
        )

    batch_tag = uuid.uuid4().hex[:8]
    now_utc = datetime.now(timezone.utc)
    # Hash one synthetic password per batch with low bcrypt rounds so 100+ actors seed quickly.
    synthetic_hash = bcrypt.hashpw(
        f"eval-{batch_tag}".encode("utf-8"),
        bcrypt.gensalt(rounds=4),
    ).decode("utf-8")

    customer_users: list[User] = []
    for idx in range(payload.customers):
        customer_users.append(
            User(
                email=f"eval_cust_{batch_tag}_{idx}@tomato.local",
                full_name=f"Eval Customer {idx + 1}",
                password_hash=synthetic_hash,
                role=UserRole.CUSTOMER,
            )
        )

    restaurant_users: list[User] = []
    for idx in range(payload.restaurants):
        restaurant_users.append(
            User(
                email=f"eval_rest_{batch_tag}_{idx}@tomato.local",
                full_name=f"Eval Restaurant {idx + 1}",
                password_hash=synthetic_hash,
                role=UserRole.RESTAURANT,
            )
        )

    rider_users: list[User] = []
    for idx in range(payload.riders):
        rider_users.append(
            User(
                email=f"eval_rider_{batch_tag}_{idx}@tomato.local",
                full_name=f"Eval Rider {idx + 1}",
                password_hash=synthetic_hash,
                role=UserRole.RIDER,
            )
        )

    db.add_all(customer_users + restaurant_users + rider_users)
    db.flush()

    restaurants: list[Restaurant] = []
    for idx, owner in enumerate(restaurant_users):
        offset = (idx % 10) * 0.0005
        restaurants.append(
            Restaurant(
                owner_id=owner.id,
                name=f"Eval Kitchen {batch_tag}-{idx + 1}",
                address="Evaluation Zone",
                lat=payload.near.lat + offset,
                lng=payload.near.lng + offset,
            )
        )

    riders: list[Rider] = []
    for user in rider_users:
        riders.append(
            Rider(
                user_id=user.id,
                capacity=payload.rider_capacity,
                is_online=True,
                last_seen_at=now_utc,
            )
        )

    db.add_all(restaurants + riders)
    db.commit()

    # Seed each rider into Redis GEO near the requested center so dispatch works immediately.
    for idx, rider in enumerate(riders):
        offset = ((idx % 15) - 7) * 0.0003
        update_rider_location(
            redis_client=redis_client,
            rider_id=rider.id,
            lat=payload.near.lat + offset,
            lng=payload.near.lng + offset,
            now_utc=now_utc,
        )

    return EvalActorsResponse(
        riders=[
            EvalRiderActor(
                id=str(rider.id),
                token=create_access_token(
                    subject=str(rider.user_id),
                    role=UserRole.RIDER.value,
                ),
                capacity=rider.capacity,
            )
            for rider in riders
        ],
        restaurants=[
            EvalActorToken(
                id=str(restaurant.id),
                token=create_access_token(
                    subject=str(restaurant.owner_id),
                    role=UserRole.RESTAURANT.value,
                ),
            )
            for restaurant in restaurants
        ],
        customers=[
            EvalActorToken(
                id=str(user.id),
                token=create_access_token(
                    subject=str(user.id),
                    role=UserRole.CUSTOMER.value,
                ),
            )
            for user in customer_users
        ],
    )
