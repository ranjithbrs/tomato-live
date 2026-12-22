import uuid
from typing import Any

from pydantic import AliasChoices, BaseModel, Field


class SupportAskRequest(BaseModel):
    """Customer support query payload."""

    order_id: uuid.UUID | None = None
    question: str = Field(
        min_length=2,
        max_length=500,
        validation_alias=AliasChoices("question", "message", "query"),
    )


class SupportAskResponse(BaseModel):
    """Data-grounded AI support answer and invoked tool trace."""

    answer: str
    order_id: uuid.UUID | None
    tools_used: list[str]
    data: dict[str, Any]
