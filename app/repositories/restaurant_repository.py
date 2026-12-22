import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.restaurant import Restaurant


def get_restaurant_by_id(db: Session, restaurant_id: uuid.UUID) -> Restaurant | None:
    """Fetch a restaurant by primary key."""
    return db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))


def list_active_restaurants(db: Session) -> list[Restaurant]:
    """Return all active restaurants ordered by creation time."""
    stmt = (
        select(Restaurant)
        .where(Restaurant.is_active.is_(True))
        .order_by(Restaurant.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def create_restaurant(db: Session, restaurant: Restaurant) -> Restaurant:
    """Persist a new restaurant row."""
    db.add(restaurant)
    db.commit()
    db.refresh(restaurant)
    return restaurant
