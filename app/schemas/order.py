import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
)

from app.models.order import OrderStatus, PaymentStatus

MoneyDecimal = Annotated[
    Decimal,
    PlainSerializer(lambda value: float(value), return_type=float, when_used="json"),
]


class OrderItemCreate(BaseModel):
    """Single item requested when placing an order."""

    name: str = Field(min_length=1, max_length=150)
    quantity: int = Field(ge=1, le=100)
    unit_price: Decimal = Field(
        gt=Decimal("0"),
        validation_alias=AliasChoices("unit_price", "price"),
    )


class OrderCreateRequest(BaseModel):
    """Payload for creating a new order."""

    restaurant_id: uuid.UUID
    items: list[OrderItemCreate] = Field(min_length=1)
    delivery_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    delivery_lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    delivery_address: str | None = Field(default=None, max_length=255)


class OrderStatusUpdateRequest(BaseModel):
    """Payload for transitioning an order to a new lifecycle state."""

    status: OrderStatus
    reason: str | None = Field(default=None, max_length=255)

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class OrderItemResponse(BaseModel):
    """Order line item returned in order responses."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    quantity: int
    unit_price: MoneyDecimal
    line_total: MoneyDecimal


class OrderStatusHistoryResponse(BaseModel):
    """Single status transition entry for an order."""

    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    changed_by_user_id: uuid.UUID | None
    reason: str | None
    created_at: datetime


class OrderResponse(BaseModel):
    """Order representation including required id, status, and total fields."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    assigned_rider_id: uuid.UUID | None
    status: OrderStatus
    payment_status: PaymentStatus
    total: MoneyDecimal
    delivery_lat: float | None
    delivery_lng: float | None
    delivery_address: str | None
    cancellation_reason: str | None
    items: list[OrderItemResponse]
    status_history: list[OrderStatusHistoryResponse]
    created_at: datetime
    updated_at: datetime
