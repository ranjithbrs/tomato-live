from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.payment import Payment


def get_payment_by_event_id(db: Session, provider_event_id: str) -> Payment | None:
    """Fetch a payment record by its unique provider event ID."""
    stmt = select(Payment).where(Payment.provider_event_id == provider_event_id)
    return db.scalar(stmt)
