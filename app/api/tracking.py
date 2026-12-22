import uuid

import redis
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.dependencies import get_current_user
from app.core.redis import get_redis_client
from app.models.user import User
from app.services.order_service import get_order_for_user
from app.services.tracking_service import stream_order_tracking

router = APIRouter(prefix="/api/orders", tags=["Tracking"])


@router.get("/{order_id}/track")
async def track_order_sse(
    order_id: uuid.UUID,
    request: Request,
    max_events: int | None = Query(default=None, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> StreamingResponse:
    """Stream live order status, rider location, and ETA updates over SSE."""
    # Verify existence and customer/actor ownership before opening the SSE stream.
    get_order_for_user(db, order_id, current_user)

    generator = stream_order_tracking(
        request=request,
        order_id=order_id,
        current_user=current_user,
        initial_db=db,
        redis_client=redis_client,
        session_factory=SessionLocal,
        max_events=max_events,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
