from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole
from app.schemas.restaurant import RestaurantCreateRequest, RestaurantResponse
from app.services.restaurant_service import get_restaurants, register_restaurant

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RestaurantResponse,
)
def create_restaurant_endpoint(
    payload: RestaurantCreateRequest,
    current_user: User = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> Restaurant:
    """Create a restaurant profile owned by the authenticated restaurant user."""
    return register_restaurant(db, current_user, payload)


@router.get("", response_model=list[RestaurantResponse])
def list_restaurants_endpoint(
    db: Session = Depends(get_db),
) -> list[Restaurant]:
    """List active restaurants."""
    return get_restaurants(db)
