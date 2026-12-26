from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services.surge_service import compute_surge_metrics

router = APIRouter(prefix="/api/dispatch", tags=["Dispatch"])


@router.get("/surge")
def get_surge_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return live city dispatch demand ratio and surge multiplier."""
    return compute_surge_metrics(db)
