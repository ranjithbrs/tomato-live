import uuid

from fastapi import APIRouter, Depends, Header, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_roles
from app.models.order import Order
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

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=OrderResponse,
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
) -> Order:
    """Transition an order along its permitted lifecycle state machine."""
    return update_order_status(db, order_id, current_user, payload)
