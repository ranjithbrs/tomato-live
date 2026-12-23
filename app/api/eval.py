import redis
from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.redis import get_redis_client
from app.schemas.eval import EvalActorsRequest, EvalActorsResponse
from app.services.eval_service import create_eval_actors

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post(
    "/actors",
    status_code=status.HTTP_201_CREATED,
    response_model=EvalActorsResponse,
)
def seed_eval_actors(
    payload: EvalActorsRequest,
    db: Session = Depends(get_db),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> EvalActorsResponse:
    """Seed evaluation actors and tokens when ENABLE_EVAL_ENDPOINTS=true."""
    return create_eval_actors(db, redis_client, payload)
