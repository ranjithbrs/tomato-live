import uuid

import redis
from fastapi import APIRouter, Depends, Header, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.core.rate_limit import rate_limit_dependency
from app.core.redis import get_redis_client
from app.models.order import Order, OrderStatus
from app.models.user import User, UserRole
from app.schemas.order import (
    OrderCreateRequest,
    OrderResponse,
    OrderStatusUpdateRequest,
)
from app.services.order_service import (
    create_order,
    get_order_for_user,
    update_order_status,
)
from app.services.outbox_service import publish_pending_outbox_events
from app.services.tracking_service import publish_order_tracking_event
from app.workers.dispatch_worker import notify_dispatch_worker

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=OrderResponse,
    dependencies=[Depends(rate_limit_dependency("orders_create"))],
)
def create_order_endpoint(
    payload: OrderCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_roles(UserRole.CUSTOMER)),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Create a new order in PENDING_PAYMENT state, honoring Idempotency-Key."""
    response_data, status_code = create_order(
        db=db,
        customer=current_user,
        payload=payload,
        raw_idempotency_key=idempotency_key,
    )
    return JSONResponse(status_code=status_code, content=response_data)


@router.get("/{order_id}", response_model=OrderResponse)
def get_order_endpoint(
    order_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Order:
    """Fetch order details after verifying ownership or assignment."""
    return get_order_for_user(db, order_id, current_user)


@router.post("/{order_id}/status", response_model=OrderResponse)
def update_order_status_endpoint(
    order_id: uuid.UUID,
    payload: OrderStatusUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> Order:
    """Transition an order along its permitted lifecycle state machine."""
    updated = update_order_status(db, order_id, current_user, payload)
    publish_order_tracking_event(redis_client, updated, event_type="status_update")
    if updated.status == OrderStatus.READY:
        try:
            publish_pending_outbox_events(db, redis_client)
        except Exception:
            # Outbox row is already durably committed; the worker will retry publishing.
            pass
        notify_dispatch_worker()
    return updated
