from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.core.database import check_database_connection
from app.core.redis import check_redis_connection

router = APIRouter(tags=["Health"])


@router.get("/health")
def health_check() -> JSONResponse:
    """Verify application, PostgreSQL, and Redis readiness."""
    db_ok = check_database_connection()
    redis_ok = check_redis_connection()
    healthy = db_ok and redis_ok

    payload = {
        "status": "ok" if healthy else "degraded",
        "database": "up" if db_ok else "down",
        "redis": "up" if redis_ok else "down",
    }
    status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=status_code, content=payload)
