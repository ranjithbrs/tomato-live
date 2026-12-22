import hashlib
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import status
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.models.dispatch import DispatchOffer, DispatchOfferStatus
from app.models.idempotency import IdempotencyRecord
from app.models.order import (
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    PaymentStatus,
)
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.repositories.order_repository import get_idempotency_record, get_order_by_id
from app.repositories.restaurant_repository import get_restaurant_by_id
from app.repositories.rider_repository import get_rider_by_id
from app.schemas.order import (
    OrderCreateRequest,
    OrderResponse,
    OrderStatusUpdateRequest,
)
from app.services.outbox_service import enqueue_order_ready_event

CREATE_ORDER_OPERATION = "CREATE_ORDER"

ALLOWED_TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PENDING_PAYMENT: {OrderStatus.CANCELLED},
    OrderStatus.PLACED: {OrderStatus.ACCEPTED, OrderStatus.CANCELLED},
    OrderStatus.ACCEPTED: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {OrderStatus.PICKED_UP},
    OrderStatus.PICKED_UP: {OrderStatus.DELIVERED},
    OrderStatus.DELIVERED: set(),
    OrderStatus.CANCELLED: set(),
}

ROLE_ALLOWED_TARGETS: dict[UserRole, set[OrderStatus]] = {
    UserRole.CUSTOMER: {OrderStatus.CANCELLED},
    UserRole.RESTAURANT: {
        OrderStatus.ACCEPTED,
        OrderStatus.READY,
        OrderStatus.CANCELLED,
    },
    UserRole.RIDER: {OrderStatus.PICKED_UP, OrderStatus.DELIVERED},
    UserRole.ADMIN: {OrderStatus.CANCELLED},
}


def _hash_request_payload(payload: OrderCreateRequest) -> str:
    canonical = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_idempotency_key(raw_key: str | None) -> str | None:
    if raw_key is None:
        return None
    cleaned = raw_key.strip()
    if not cleaned:
        raise AppError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_IDEMPOTENCY_KEY",
            message="Idempotency-Key header cannot be blank.",
        )
    if len(cleaned) > 128:
        raise AppError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_IDEMPOTENCY_KEY",
            message="Idempotency-Key header must not exceed 128 characters.",
        )
    return cleaned


def _replay_or_reject_idempotency(
    existing: IdempotencyRecord,
    request_hash: str,
) -> tuple[dict[str, Any], int]:
    if existing.request_hash != request_hash:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="IDEMPOTENCY_CONFLICT",
            message="Idempotency-Key was already used with a different request payload.",
        )
    return existing.response_body, existing.response_status_code


def create_order(
    db: Session,
    customer: User,
    payload: OrderCreateRequest,
    raw_idempotency_key: str | None,
) -> tuple[dict[str, Any], int]:
    """Create a new order in PENDING_PAYMENT state, honoring Idempotency-Key."""
    idempotency_key = _normalize_idempotency_key(raw_idempotency_key)
    request_hash = _hash_request_payload(payload)

    if idempotency_key is not None:
        existing = get_idempotency_record(
            db, customer.id, CREATE_ORDER_OPERATION, idempotency_key
        )
        if existing is not None:
            return _replay_or_reject_idempotency(existing, request_hash)

    restaurant = get_restaurant_by_id(db, payload.restaurant_id)
    if restaurant is None or not restaurant.is_active:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="RESTAURANT_NOT_FOUND",
            message="Restaurant was not found or is inactive.",
        )

    order_items: list[OrderItem] = []
    total = Decimal("0.00")
    for item in payload.items:
        unit_price = item.unit_price.quantize(Decimal("0.01"))
        line_total = (unit_price * item.quantity).quantize(Decimal("0.01"))
        total += line_total
        order_items.append(
            OrderItem(
                name=item.name.strip(),
                quantity=item.quantity,
                unit_price=unit_price,
                line_total=line_total,
            )
        )

    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=OrderStatus.PENDING_PAYMENT,
        payment_status=PaymentStatus.PENDING,
        total=total,
        delivery_lat=(
            payload.delivery_lat if payload.delivery_lat is not None else restaurant.lat
        ),
        delivery_lng=(
            payload.delivery_lng if payload.delivery_lng is not None else restaurant.lng
        ),
        delivery_address=payload.delivery_address,
        items=order_items,
        status_history=[
            OrderStatusHistory(
                from_status=None,
                to_status=OrderStatus.PENDING_PAYMENT.value,
                changed_by_user_id=customer.id,
                reason="Order created; awaiting payment verification.",
            )
        ],
    )

    db.add(order)
    db.flush()

    response_data = OrderResponse.model_validate(order).model_dump(mode="json")

    if idempotency_key is not None:
        db.add(
            IdempotencyRecord(
                user_id=customer.id,
                operation=CREATE_ORDER_OPERATION,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                response_status_code=status.HTTP_201_CREATED,
                response_body=response_data,
                resource_id=order.id,
            )
        )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idempotency_key is not None:
            existing = get_idempotency_record(
                db, customer.id, CREATE_ORDER_OPERATION, idempotency_key
            )
            if existing is not None:
                return _replay_or_reject_idempotency(existing, request_hash)
        raise exc

    return response_data, status.HTTP_201_CREATED


def _assert_order_access(order: Order, user: User) -> None:
    if user.role == UserRole.ADMIN:
        return
    if user.role == UserRole.CUSTOMER and order.customer_id == user.id:
        return
    if user.role == UserRole.RESTAURANT and order.restaurant.owner_id == user.id:
        return
    if user.role == UserRole.RIDER:
        if order.assigned_rider is not None and order.assigned_rider.user_id == user.id:
            return
        if order.assigned_rider_id == user.id:
            return

    raise AppError(
        status_code=status.HTTP_403_FORBIDDEN,
        code="FORBIDDEN",
        message="You do not have permission to access this order.",
    )


def get_order_for_user(db: Session, order_id: uuid.UUID, user: User) -> Order:
    """Return an order after verifying the requester owns or handles it."""
    order = get_order_by_id(db, order_id)
    if order is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order was not found.",
        )
    _assert_order_access(order, user)
    return order


def update_order_status(
    db: Session,
    order_id: uuid.UUID,
    user: User,
    payload: OrderStatusUpdateRequest,
) -> Order:
    """Validate ownership, role permissions, and state machine transitions."""
    order = get_order_by_id(db, order_id, for_update=True)
    if order is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order was not found.",
        )

    _assert_order_access(order, user)

    target_status = payload.status
    allowed_for_role = ROLE_ALLOWED_TARGETS.get(user.role, set())
    if target_status not in allowed_for_role:
        raise AppError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="ROLE_TRANSITION_FORBIDDEN",
            message=f"Role {user.role.value} cannot transition an order to {target_status.value}.",
        )

    if target_status == OrderStatus.ACCEPTED and order.payment_status != PaymentStatus.SUCCEEDED:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="PAYMENT_REQUIRED",
            message="Order cannot be accepted before payment verification succeeds.",
        )

    allowed_next = ALLOWED_TRANSITIONS.get(order.status, set())
    if target_status not in allowed_next:
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition order from {order.status.value} to {target_status.value}.",
        )

    if (
        target_status == OrderStatus.CANCELLED
        and user.role == UserRole.CUSTOMER
        and order.status not in {OrderStatus.PENDING_PAYMENT, OrderStatus.PLACED}
    ):
        raise AppError(
            status_code=status.HTTP_409_CONFLICT,
            code="CANCELLATION_NOT_ALLOWED",
            message="Customers can only cancel an order before the restaurant accepts it.",
        )

    now = datetime.now(timezone.utc)
    previous_status = order.status
    order.status = target_status

    if target_status == OrderStatus.ACCEPTED:
        order.accepted_at = now
    elif target_status == OrderStatus.READY:
        order.ready_at = now
        enqueue_order_ready_event(db, order, order.restaurant)
    elif target_status == OrderStatus.PICKED_UP:
        order.picked_up_at = now
    elif target_status == OrderStatus.DELIVERED:
        order.delivered_at = now
        if order.assigned_rider_id is not None:
            rider = get_rider_by_id(db, order.assigned_rider_id, for_update=True)
            if rider is not None:
                db.execute(
                    update(Rider)
                    .where(Rider.id == rider.id, Rider.active_orders_count > 0)
                    .values(active_orders_count=Rider.active_orders_count - 1)
                )
    elif target_status == OrderStatus.CANCELLED:
        order.cancelled_at = now
        order.cancellation_reason = payload.reason
        if order.assigned_rider_id is not None:
            rider = get_rider_by_id(db, order.assigned_rider_id, for_update=True)
            if rider is not None:
                db.execute(
                    update(Rider)
                    .where(Rider.id == rider.id, Rider.active_orders_count > 0)
                    .values(active_orders_count=Rider.active_orders_count - 1)
                )
        db.execute(
            update(DispatchOffer)
            .where(
                DispatchOffer.order_id == order.id,
                DispatchOffer.status == DispatchOfferStatus.PENDING,
            )
            .values(status=DispatchOfferStatus.CANCELLED, responded_at=now)
        )

    db.add(
        OrderStatusHistory(
            order_id=order.id,
            from_status=previous_status.value,
            to_status=target_status.value,
            changed_by_user_id=user.id,
            reason=payload.reason,
        )
    )
    db.commit()

    refreshed = get_order_by_id(db, order.id)
    assert refreshed is not None
    return refreshed
