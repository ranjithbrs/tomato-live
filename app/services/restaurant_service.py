from sqlalchemy.orm import Session

from app.models.restaurant import Restaurant
from app.models.user import User
from app.repositories.restaurant_repository import (
    create_restaurant,
    list_active_restaurants,
)
from app.schemas.restaurant import RestaurantCreateRequest


def register_restaurant(
    db: Session,
    owner: User,
    payload: RestaurantCreateRequest,
) -> Restaurant:
    """Create a restaurant owned by the authenticated user."""
    restaurant = Restaurant(
        owner_id=owner.id,
        name=payload.name.strip(),
        address=payload.address.strip() if payload.address else None,
        lat=payload.lat,
        lng=payload.lng,
    )
    return create_restaurant(db, restaurant)


def get_restaurants(db: Session) -> list[Restaurant]:
    """List active restaurants."""
    return list_active_restaurants(db)
