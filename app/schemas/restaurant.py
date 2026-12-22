import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class RestaurantCreateRequest(BaseModel):
    """Payload for registering a restaurant profile."""

    name: str = Field(min_length=2, max_length=150)
    address: str | None = Field(default=None, max_length=255)
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class RestaurantResponse(BaseModel):
    """Restaurant representation returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    address: str | None
    lat: float
    lng: float
    is_active: bool
    created_at: datetime
