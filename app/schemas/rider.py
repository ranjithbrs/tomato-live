import math
import uuid
from datetime import datetime

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator


class RiderCreateRequest(BaseModel):
    """Payload for creating a rider profile."""

    capacity: int = Field(default=2, ge=1, le=20)


class RiderResponse(BaseModel):
    """Rider profile returned by API endpoints."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    capacity: int
    active_orders_count: int
    is_online: bool
    last_seen_at: datetime | None
    created_at: datetime


class RiderLocationUpdateRequest(BaseModel):
    """GPS coordinate update sent every ~5 seconds by a rider."""

    lat: float = Field(
        ge=-90.0,
        le=90.0,
        validation_alias=AliasChoices("lat", "latitude"),
    )
    lng: float = Field(
        ge=-180.0,
        le=180.0,
        validation_alias=AliasChoices("lng", "lon", "longitude"),
    )

    @field_validator("lat", "lng")
    @classmethod
    def ensure_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Coordinate must be a finite number.")
        return value


class RiderLocationResponse(BaseModel):
    """Acknowledgement returned after recording a rider GPS ping."""

    rider_id: uuid.UUID
    lat: float
    lng: float
    is_online: bool
    last_seen_at: datetime
