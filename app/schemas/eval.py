from pydantic import BaseModel, Field


class EvalNearLocation(BaseModel):
    """Center coordinates around which evaluation actors are placed."""

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class EvalActorsRequest(BaseModel):
    """Request schema for POST /api/eval/actors."""

    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=100)
    customers: int = Field(ge=0, le=500)
    near: EvalNearLocation
    rider_capacity: int = Field(default=2, ge=1, le=20)


class EvalRiderActor(BaseModel):
    """Seeded rider details returned by POST /api/eval/actors."""

    id: str
    token: str
    capacity: int


class EvalActorToken(BaseModel):
    """Seeded restaurant or customer details returned by POST /api/eval/actors."""

    id: str
    token: str


class EvalActorsResponse(BaseModel):
    """Exact evaluation response structure for POST /api/eval/actors."""

    riders: list[EvalRiderActor]
    restaurants: list[EvalActorToken]
    customers: list[EvalActorToken]
