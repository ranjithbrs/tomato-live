import uuid
from decimal import Decimal

from pydantic import BaseModel, Field

from app.models.order import OrderStatus


class PaymentWebhookData(BaseModel):
    """Order payment details nested inside a webhook event."""

    order_id: uuid.UUID
    amount: Decimal = Field(gt=Decimal("0"))


class PaymentWebhookEvent(BaseModel):
    """Webhook payload sent by the payment provider."""

    id: str = Field(min_length=1, max_length=128)
    type: str = Field(min_length=1, max_length=64)
    data: PaymentWebhookData


class PaymentWebhookResponse(BaseModel):
    """Result returned by POST /api/payments/webhook."""

    status: str
    event_id: str
    order_id: uuid.UUID
    order_status: OrderStatus
