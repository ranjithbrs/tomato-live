import uuid

from pydantic import BaseModel

from app.models.dispatch import DispatchOfferStatus


class RiderOfferItem(BaseModel):
    """Single pending offer returned by GET /api/riders/{id}/offers."""

    offer_id: str
    order_id: str


class RiderOffersResponse(BaseModel):
    """Exact evaluation response format for active rider offers."""

    offers: list[RiderOfferItem]


class AcceptOfferResponse(BaseModel):
    """Confirmation returned when a rider accepts a delivery offer."""

    offer_id: uuid.UUID
    order_id: uuid.UUID
    rider_id: uuid.UUID
    status: DispatchOfferStatus


class RejectOfferResponse(BaseModel):
    """Confirmation returned when a rider declines a delivery offer."""

    offer_id: uuid.UUID
    order_id: uuid.UUID
    rider_id: uuid.UUID
    status: DispatchOfferStatus
