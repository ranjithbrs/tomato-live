import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.rider import Rider


def get_rider_by_id(
    db: Session,
    rider_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Rider | None:
    """Fetch a rider by primary key."""
    stmt = select(Rider).where(Rider.id == rider_id)
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def get_rider_by_user_id(db: Session, user_id: uuid.UUID) -> Rider | None:
    """Fetch a rider profile by user ID."""
    stmt = select(Rider).where(Rider.user_id == user_id)
    return db.scalar(stmt)


def create_rider(db: Session, rider: Rider) -> Rider:
    """Persist a new rider row."""
    db.add(rider)
    db.commit()
    db.refresh(rider)
    return rider
