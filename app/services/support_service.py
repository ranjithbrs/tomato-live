import uuid
from datetime import datetime, timezone
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.order import Order, OrderStatus
from app.models.user import User
from app.repositories.order_repository import get_order_by_id
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.eta_service import compute_order_eta
from app.services.location_service import get_rider_location as fetch_rider_location
from app.services.order_service import get_order_for_user

_MUTATION_KEYWORDS = (
    "cancel my order",
    "mark my order",
    "change status",
    "assign rider",
    "reassign",
    "override",
    "refund",
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def get_order_status(db: Session, order_id: uuid.UUID) -> dict[str, Any] | None:
    """Backend tool: fetch authoritative order status and milestone timestamps."""
    order = get_order_by_id(db, order_id)
    if order is None:
        return None
    return {
        "order_id": str(order.id),
        "status": order.status.value,
        "payment_status": order.payment_status.value,
        "assigned_rider_id": (
            str(order.assigned_rider_id) if order.assigned_rider_id else None
        ),
        "created_at": order.created_at.isoformat(),
        "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
        "ready_at": order.ready_at.isoformat() if order.ready_at else None,
        "picked_up_at": order.picked_up_at.isoformat() if order.picked_up_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
    }


def get_rider_location(
    db: Session,
    redis_client: redis.Redis,
    order_id: uuid.UUID,
) -> dict[str, Any]:
    """Backend tool: retrieve assigned rider's live coordinates from Redis."""
    order = get_order_by_id(db, order_id)
    if order is None:
        return {"available": False, "reason": "order_not_found"}
    if order.assigned_rider_id is None:
        return {"available": False, "reason": "rider_unassigned"}

    loc = fetch_rider_location(redis_client, order.assigned_rider_id)
    if loc is None:
        return {
            "available": False,
            "rider_id": str(order.assigned_rider_id),
            "reason": "location_unavailable",
        }

    return {
        "available": True,
        "rider_id": str(order.assigned_rider_id),
        "lat": loc["lat"],
        "lng": loc["lng"],
        "is_online": loc["is_online"],
        "last_seen_at": loc["last_seen_at"],
    }


def calculate_order_eta(
    db: Session,
    redis_client: redis.Redis,
    order_id: uuid.UUID,
) -> dict[str, Any]:
    """Backend tool: calculate estimated ETA from live coordinates."""
    order = get_order_by_id(db, order_id)
    if order is None:
        return {
            "eta_minutes": None,
            "distance_km": None,
            "is_estimate": True,
            "basis": "order_not_found",
        }
    return compute_order_eta(order, redis_client)


def classify_delay_reason(
    db: Session,
    redis_client: redis.Redis,
    order_id: uuid.UUID,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Backend tool: classify operational delay reason from order timestamps and rider state."""
    order = get_order_by_id(db, order_id)
    if order is None:
        return {
            "delay_code": "ORDER_NOT_FOUND",
            "is_delayed": False,
            "summary": "Order could not be found.",
        }

    current_time = now_utc or datetime.now(timezone.utc)

    if order.status == OrderStatus.PENDING_PAYMENT:
        return {
            "delay_code": "AWAITING_PAYMENT",
            "is_delayed": False,
            "summary": "Order is awaiting verified payment confirmation before preparation can begin.",
        }
    if order.status == OrderStatus.CANCELLED:
        return {
            "delay_code": "CANCELLED",
            "is_delayed": False,
            "summary": "Order was cancelled.",
        }
    if order.status == OrderStatus.DELIVERED:
        return {
            "delay_code": "COMPLETED",
            "is_delayed": False,
            "summary": "Order has already been delivered.",
        }

    if order.status == OrderStatus.PLACED:
        waited_min = (current_time - _ensure_utc(order.created_at)).total_seconds() / 60.0
        if waited_min > 5.0:
            return {
                "delay_code": "RESTAURANT_ACCEPTANCE_DELAY",
                "is_delayed": True,
                "summary": f"Restaurant has not accepted the order yet ({int(waited_min)} min elapsed).",
            }
        return {
            "delay_code": "ON_TRACK",
            "is_delayed": False,
            "summary": "Order was recently placed and is awaiting restaurant acceptance.",
        }

    if order.status == OrderStatus.ACCEPTED:
        ref_time = _ensure_utc(order.accepted_at or order.created_at)
        prep_min = (current_time - ref_time).total_seconds() / 60.0
        if prep_min > 15.0:
            return {
                "delay_code": "RESTAURANT_PREP_DELAY",
                "is_delayed": True,
                "summary": f"Restaurant preparation is taking longer than expected ({int(prep_min)} min since acceptance).",
            }
        return {
            "delay_code": "ON_TRACK",
            "is_delayed": False,
            "summary": "Restaurant is preparing your order.",
        }

    if order.status == OrderStatus.READY and order.assigned_rider_id is None:
        ref_time = _ensure_utc(order.ready_at or order.created_at)
        wait_min = (current_time - ref_time).total_seconds() / 60.0
        return {
            "delay_code": "DISPATCH_SEARCHING",
            "is_delayed": wait_min > 3.0,
            "summary": "Food is ready and dispatch is searching for the nearest available rider.",
        }

    if order.assigned_rider_id is not None:
        loc = fetch_rider_location(redis_client, order.assigned_rider_id)
        if loc is None or not loc.get("is_online"):
            return {
                "delay_code": "RIDER_OFFLINE_OR_STALE",
                "is_delayed": True,
                "summary": "Assigned rider's live GPS signal is currently unavailable or stale.",
            }

    if order.status == OrderStatus.READY and order.ready_at is not None:
        pickup_wait_min = (
            current_time - _ensure_utc(order.ready_at)
        ).total_seconds() / 60.0
        if pickup_wait_min > 10.0:
            return {
                "delay_code": "RIDER_PICKUP_DELAY",
                "is_delayed": True,
                "summary": f"Rider is on the way to pick up the order ({int(pickup_wait_min)} min since ready).",
            }

    if order.status == OrderStatus.PICKED_UP and order.picked_up_at is not None:
        transit_min = (
            current_time - _ensure_utc(order.picked_up_at)
        ).total_seconds() / 60.0
        if transit_min > 25.0:
            return {
                "delay_code": "IN_TRANSIT_DELAY",
                "is_delayed": True,
                "summary": f"Delivery transit has exceeded 25 minutes ({int(transit_min)} min in transit).",
            }

    return {
        "delay_code": "ON_TRACK",
        "is_delayed": False,
        "summary": "Delivery is progressing normally.",
    }


def _build_grounded_answer(
    question: str,
    status_data: dict[str, Any],
    rider_location: dict[str, Any],
    eta_data: dict[str, Any],
    delay_data: dict[str, Any],
) -> str:
    lower_q = question.lower()
    order_status = status_data["status"]

    parts = [f"Your order ({status_data['order_id']}) is currently {order_status}."]

    if "late" in lower_q or "delay" in lower_q or "why" in lower_q:
        parts.append(delay_data["summary"])
    elif order_status in {OrderStatus.PENDING_PAYMENT.value, OrderStatus.CANCELLED.value}:
        parts.append(delay_data["summary"])

    if rider_location.get("available"):
        parts.append(
            f"Rider {rider_location['rider_id']} was last reported at "
            f"({rider_location['lat']:.4f}, {rider_location['lng']:.4f})."
        )
    else:
        parts.append("Live rider location is not currently available.")

    if eta_data.get("eta_minutes") is not None:
        parts.append(
            f"Estimated delivery time is about {eta_data['eta_minutes']} minute(s) "
            f"(~{eta_data['distance_km']} km remaining, estimate only)."
        )
    elif order_status not in {OrderStatus.DELIVERED.value, OrderStatus.CANCELLED.value}:
        parts.append("An ETA estimate is not available until a rider's live location is active.")

    return " ".join(parts)


def answer_support_question(
    db: Session,
    redis_client: redis.Redis,
    current_user: User,
    payload: SupportAskRequest,
) -> SupportAskResponse:
    """Answer a customer delivery question strictly using verified backend tool outputs."""
    lower_q = payload.question.lower()
    if any(phrase in lower_q for phrase in _MUTATION_KEYWORDS):
        return SupportAskResponse(
            answer=(
                "I can only check delivery status, live rider location, ETA estimates, "
                "and delay reasons. I cannot modify orders or rider assignments directly."
            ),
            order_id=payload.order_id,
            tools_used=[],
            data={},
        )

    if payload.order_id is not None:
        order = get_order_for_user(db, payload.order_id, current_user)
    else:
        order = db.scalar(
            select(Order)
            .where(Order.customer_id == current_user.id)
            .order_by(Order.created_at.desc())
            .limit(1)
        )
        if order is None:
            return SupportAskResponse(
                answer="No orders were found on your account yet.",
                order_id=None,
                tools_used=[],
                data={},
            )

    status_data = get_order_status(db, order.id)
    assert status_data is not None
    rider_location = get_rider_location(db, redis_client, order.id)
    eta_data = calculate_order_eta(db, redis_client, order.id)
    delay_data = classify_delay_reason(db, redis_client, order.id)

    tools_used = [
        "get_order_status",
        "get_rider_location",
        "calculate_order_eta",
        "classify_delay_reason",
    ]
    answer = _build_grounded_answer(
        question=payload.question,
        status_data=status_data,
        rider_location=rider_location,
        eta_data=eta_data,
        delay_data=delay_data,
    )

    return SupportAskResponse(
        answer=answer,
        order_id=order.id,
        tools_used=tools_used,
        data={
            "order_status": status_data,
            "rider_location": rider_location,
            "eta": eta_data,
            "delay_reason": delay_data,
        },
    )
