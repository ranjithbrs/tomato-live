import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User


def get_user_by_email(db: Session, email: str) -> User | None:
    """Fetch a user by normalized email address."""
    stmt = select(User).where(User.email == email)
    return db.scalar(stmt)


def get_user_by_id(db: Session, user_id: uuid.UUID) -> User | None:
    """Fetch a user by primary key."""
    stmt = select(User).where(User.id == user_id)
    return db.scalar(stmt)


def create_user(db: Session, user: User) -> User:
    """Persist a new user row and refresh database-generated fields."""
    db.add(user)
    db.commit()
    db.refresh(user)
    return user
