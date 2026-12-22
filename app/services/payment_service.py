import hashlib
import hmac
import time
from decimal import Decimal

from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.order import OrderStatus, OrderStatusHistory, PaymentStatus
from app.models.payment import Payment
from app.repositories.order_repository import get_order_by_id
from app.repositories.payment_repository import get_payment_by_event_id
from app.schemas.payment import PaymentWebhookEvent, PaymentWebhookResponse


def _parse_signature_header(signature_header: str) -> tuple[int, list[str]]:
    timestamp: int | None = None
    signatures: list[str] = []

    for part in signature_header.split(","):
        piece = part.strip()
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise AppError(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    code="INVALID_WEBHOOK_SIGNATURE",
                    message="Webhook signature timestamp is invalid.",
                ) from exc
        elif key == "v1" and value:
            signatures.append(value.lower())

    if timestamp is None or not signatures:
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_WEBHOOK_SIGNATURE",
            message="Webhook X-Signature header is malformed.",
        )

    return timestamp, signatures


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    now_unix: int | None = None,
) -> int:
    """Verify HMAC-SHA256 webhook signature and replay tolerance window."""
    settings = get_settings()
    secret = settings.payment_webhook_secret
    if not secret:
        raise AppError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="WEBHOOK_SECRET_NOT_CONFIGURED",
            message="Payment webhook secret is not configured.",
        )

    if not signature_header:
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="MISSING_WEBHOOK_SIGNATURE",
            message="Missing X-Signature header.",
        )

    timestamp, signatures = _parse_signature_header(signature_header)
    current_unix = now_unix if now_unix is not None else int(time.time())
    if abs(current_unix - timestamp) > settings.payment_webhook_tolerance_seconds:
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="EXPIRED_WEBHOOK_TIMESTAMP",
            message="Webhook signature timestamp is outside the allowed tolerance window.",
        )

    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest().lower()

    if not any(hmac.compare_digest(candidate, expected_sig) for candidate in signatures):
        raise AppError(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_WEBHOOK_SIGNATURE",
            message="Webhook signature verification failed.",
        )

    return timestamp


def process_payment_webhook(
    db: Session,
    event: PaymentWebhookEvent,
) -> PaymentWebhookResponse:
    """Process a verified payment event idempotently and update order state."""
    existing = get_payment_by_event_id(db, event.id)
    if existing is not None:
        order = get_order_by_id(db, existing.order_id)
        order_status = order.status if order is not None else OrderStatus.PLACED
        return PaymentWebhookResponse(
            status="already_processed",
            event_id=event.id,
            order_id=existing.order_id,
            order_status=order_status,
        )

    order = get_order_by_id(db, event.data.order_id, for_update=True)
    if order is None:
        raise AppError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="ORDER_NOT_FOUND",
            message="Order referenced by payment event was not found.",
        )

    event_amount = event.data.amount.quantize(Decimal("0.01"))

    if event.type == "payment.succeeded":
        if event_amount != order.total:
            raise AppError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="PAYMENT_AMOUNT_MISMATCH",
                message="Payment amount does not match the order total.",
            )

        if (
            order.payment_status == PaymentStatus.SUCCEEDED
            or order.status != OrderStatus.PENDING_PAYMENT
        ):
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="INVALID_ORDER_PAYMENT_STATE",
                message=f"Order cannot accept payment in status {order.status.value}.",
            )

        db.add(
            Payment(
                provider_event_id=event.id,
                order_id=order.id,
                event_type=event.type,
                amount=event_amount,
                status=PaymentStatus.SUCCEEDED,
            )
        )
        previous_status = order.status
        order.payment_status = PaymentStatus.SUCCEEDED
        order.status = OrderStatus.PLACED
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                from_status=previous_status.value,
                to_status=OrderStatus.PLACED.value,
                changed_by_user_id=None,
                reason=f"Verified payment webhook {event.id}",
            )
        )
        outcome = "processed"
    elif event.type == "payment.failed":
        db.add(
            Payment(
                provider_event_id=event.id,
                order_id=order.id,
                event_type=event.type,
                amount=event_amount,
                status=PaymentStatus.FAILED,
            )
        )
        if order.status == OrderStatus.PENDING_PAYMENT:
            order.payment_status = PaymentStatus.FAILED
        outcome = "recorded_failure"
    else:
        return PaymentWebhookResponse(
            status="ignored",
            event_id=event.id,
            order_id=order.id,
            order_status=order.status,
        )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        duplicate = get_payment_by_event_id(db, event.id)
        if duplicate is not None:
            refreshed_order = get_order_by_id(db, duplicate.order_id)
            return PaymentWebhookResponse(
                status="already_processed",
                event_id=event.id,
                order_id=duplicate.order_id,
                order_status=(
                    refreshed_order.status
                    if refreshed_order is not None
                    else OrderStatus.PLACED
                ),
            )
        raise exc

    return PaymentWebhookResponse(
        status=outcome,
        event_id=event.id,
        order_id=order.id,
        order_status=order.status,
    )
