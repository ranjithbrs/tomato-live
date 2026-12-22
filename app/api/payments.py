import json

import redis
from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.errors import AppError
from app.core.redis import get_redis_client
from app.repositories.order_repository import get_order_by_id
from app.schemas.payment import PaymentWebhookEvent, PaymentWebhookResponse
from app.services.payment_service import (
    process_payment_webhook,
    verify_webhook_signature,
)
from app.services.tracking_service import publish_order_tracking_event

router = APIRouter(prefix="/api/payments", tags=["Payments"])


@router.post("/webhook", response_model=PaymentWebhookResponse)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> PaymentWebhookResponse:
    """Verify signed payment provider webhook and mark order PLACED on success."""
    raw_body = await request.body()
    verify_webhook_signature(raw_body=raw_body, signature_header=x_signature)

    try:
        payload_dict = json.loads(raw_body.decode("utf-8"))
        event = PaymentWebhookEvent.model_validate(payload_dict)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_JSON",
            message="Webhook body must be valid JSON.",
        ) from exc
    except ValidationError as exc:
        details = [
            {
                "field": ".".join(str(part) for part in err["loc"]),
                "message": err["msg"],
                "type": err["type"],
            }
            for err in exc.errors()
        ]
        raise AppError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="VALIDATION_ERROR",
            message="Webhook payload validation failed.",
            details=details,
        ) from exc

    result = process_payment_webhook(db, event)
    if result.status == "processed":
        order = get_order_by_id(db, result.order_id)
        if order is not None:
            publish_order_tracking_event(
                redis_client, order, event_type="payment_succeeded"
            )
    return result
