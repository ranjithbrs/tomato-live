from datetime import datetime, timezone

import redis
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.outbox import OutboxEvent, OutboxStatus
from app.models.restaurant import Restaurant
from app.repositories.dispatch_repository import get_pending_outbox_events

DISPATCH_QUEUE_KEY = "queue:dispatch"
ORDER_READY_EVENT = "ORDER_READY"


def enqueue_order_ready_event(
    db: Session,
    order: Order,
    restaurant: Restaurant,
) -> OutboxEvent:
    """Write an ORDER_READY outbox row inside the active database transaction."""
    event = OutboxEvent(
        event_type=ORDER_READY_EVENT,
        aggregate_id=order.id,
        payload={
            "order_id": str(order.id),
            "restaurant_id": str(order.restaurant_id),
            "lat": restaurant.lat,
            "lng": restaurant.lng,
        },
        status=OutboxStatus.PENDING,
    )
    db.add(event)
    return event


def publish_pending_outbox_events(
    db: Session,
    redis_client: redis.Redis,
    *,
    limit: int = 100,
) -> int:
    """Publish pending outbox events to the Redis dispatch queue."""
    events = get_pending_outbox_events(db, limit=limit)
    if not events:
        return 0

    order_ids: list[str] = []
    for event in events:
        order_id = event.payload.get("order_id")
        if order_id:
            order_ids.append(str(order_id))

    if order_ids:
        redis_client.rpush(DISPATCH_QUEUE_KEY, *order_ids)

    now_utc = datetime.now(timezone.utc)
    for event in events:
        event.status = OutboxStatus.PUBLISHED
        event.published_at = now_utc

    db.commit()
    return len(events)
