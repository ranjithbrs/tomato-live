import redis
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_roles
from app.core.rate_limit import rate_limit_dependency
from app.core.redis import get_redis_client
from app.models.user import User, UserRole
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.support_service import answer_support_question

router = APIRouter(prefix="/api/support", tags=["AI Support"])


@router.post(
    "/ask",
    response_model=SupportAskResponse,
    dependencies=[Depends(rate_limit_dependency("support_ask"))],
)
def ask_support_endpoint(
    payload: SupportAskRequest,
    current_user: User = Depends(require_roles(UserRole.CUSTOMER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> SupportAskResponse:
    """Answer customer delivery questions strictly from live backend tool outputs."""
    return answer_support_question(db, redis_client, current_user, payload)
