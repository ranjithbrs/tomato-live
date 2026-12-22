import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

import redis
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.repositories.order_repository import get_order_by_id
from app.services.eta_service import compute_order_eta, haversine_km
from app.services.location_service import get_rider_location
from app.services.order_service import get_order_for_user

TRACK_CHANNEL_PREFIX = "order:track:"
TERMINAL_STATUSES = {OrderStatus.DELIVERED, OrderStatus.CANCELLED}


def order_tracking_channel(order_id: uuid.UUID | str) -> str:
    """Redis Pub/Sub channel name for a single order's realtime stream."""
    return f"{TRACK_CHANNEL_PREFIX}{order_id}"


def build_tracking_snapshot(
    order: Order,
    redis_client: redis.Redis,
) -> dict[str, Any]:
    """Assemble current order status, rider location, and estimated ETA."""
    rider_location = None
    if order.assigned_rider_id is not None:
        rider_location = get_rider_location(redis_client, order.assigned_rider_id)

    eta = compute_order_eta(order, redis_client)
    return {
        "order_id": str(order.id),
        "status": order.status.value,
        "payment_status": order.payment_status.value,
        "assigned_rider_id": (
            str(order.assigned_rider_id) if order.assigned_rider_id else None
        ),
        "rider_location": rider_location,
        "eta": eta,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def publish_order_tracking_event(
    redis_client: redis.Redis,
    order: Order,
    event_type: str = "order_update",
) -> None:
    """Best-effort publish of an order status or rider update to Redis Pub/Sub."""
    try:
        payload = build_tracking_snapshot(order, redis_client)
        message = json.dumps({"event": event_type, "data": payload})
        redis_client.publish(order_tracking_channel(order.id), message)
    except Exception:
        # Realtime push is best-effort; reconnecting clients still fetch current DB state.
        pass


def publish_rider_tracking_updates(
    db: Session,
    redis_client: redis.Redis,
    rider_id: uuid.UUID,
    new_lat: float,
    new_lng: float,
) -> None:
    """Publish location/ETA updates for active orders assigned to this rider."""
    active_orders = list(
        db.scalars(
            select(Order).where(
                Order.assigned_rider_id == rider_id,
                Order.status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]),
            )
        ).all()
    )
    if not active_orders:
        return

    last_pub_key = f"rider:track_last:{rider_id}"
    should_publish = True
    try:
        prev = redis_client.hgetall(last_pub_key)
        if prev and "lat" in prev and "lng" in prev:
            moved_km = haversine_km(
                float(prev["lat"]), float(prev["lng"]), new_lat, new_lng
            )
            # Only recalculate/publish if rider moved at least ~25m or was not published yet.
            should_publish = moved_km >= 0.025
    except Exception:
        should_publish = True

    if not should_publish:
        return

    try:
        redis_client.hset(
            last_pub_key,
            mapping={"lat": str(new_lat), "lng": str(new_lng)},
        )
        redis_client.expire(last_pub_key, 3600)
    except Exception:
        pass

    for order in active_orders:
        hydrated = get_order_by_id(db, order.id)
        if hydrated is not None:
            publish_order_tracking_event(
                redis_client, hydrated, event_type="location_update"
            )


def _format_sse(event_name: str, data: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"


async def stream_order_tracking(
    request: Request,
    order_id: uuid.UUID,
    current_user: User,
    initial_db: Session,
    redis_client: redis.Redis,
    session_factory: sessionmaker[Session] | None = None,
    max_events: int | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames for an order's initial state and live updates."""
    order = get_order_for_user(initial_db, order_id, current_user)
    initial_snapshot = build_tracking_snapshot(order, redis_client)
    yield _format_sse("snapshot", initial_snapshot)

    if order.status in TERMINAL_STATUSES:
        return

    if max_events is not None and max_events <= 1:
        return

    settings = get_settings()
    channel = order_tracking_channel(order_id)
    pubsub = redis_client.pubsub()
    pubsub.subscribe(channel)

    sent_count = 1
    idle_elapsed = 0.0
    poll_step = 0.25

    try:
        while True:
            if await request.is_disconnected():
                break

            message = await asyncio.to_thread(
                pubsub.get_message,
                True,
                poll_step,
            )
            if message is not None and message.get("type") == "message":
                idle_elapsed = 0.0
                raw_data = message.get("data")
                try:
                    parsed = json.loads(str(raw_data))
                    event_name = parsed.get("event", "order_update")
                    event_payload = parsed.get("data", parsed)
                except (TypeError, ValueError):
                    continue

                yield _format_sse(event_name, event_payload)
                sent_count += 1

                if event_payload.get("status") in {
                    OrderStatus.DELIVERED.value,
                    OrderStatus.CANCELLED.value,
                }:
                    break
                if max_events is not None and sent_count >= max_events:
                    break
            else:
                idle_elapsed += poll_step
                if idle_elapsed >= settings.sse_keepalive_seconds:
                    idle_elapsed = 0.0
                    yield ": keepalive\n\n"
                    if session_factory is not None:
                        with session_factory() as check_db:
                            latest = get_order_by_id(check_db, order_id)
                            if latest is not None and latest.status in TERMINAL_STATUSES:
                                yield _format_sse(
                                    "order_update",
                                    build_tracking_snapshot(latest, redis_client),
                                )
                                break
    finally:
        try:
            pubsub.unsubscribe(channel)
            pubsub.close()
        except Exception:
            pass
