from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.order import Order, OrderStatus
from app.models.rider import Rider


def compute_surge_metrics(db: Session) -> dict[str, Any]:
    """Compute real-time dispatch demand vs available rider capacity."""
    active_ready_orders = int(
        db.scalar(
            select(func.count(Order.id)).where(
                Order.status == OrderStatus.READY,
                Order.assigned_rider_id.is_(None),
            )
        )
        or 0
    )

    available_slots = int(
        db.scalar(
            select(
                func.coalesce(
                    func.sum(Rider.capacity - Rider.active_orders_count),
                    0,
                )
            ).where(
                Rider.is_online.is_(True),
                Rider.active_orders_count < Rider.capacity,
            )
        )
        or 0
    )

    demand_ratio = round(active_ready_orders / max(available_slots, 1), 2)

    if active_ready_orders == 0 or demand_ratio <= 0.75:
        surge_multiplier = 1.0
        surge_level = "NORMAL"
    elif demand_ratio <= 1.25:
        surge_multiplier = 1.25
        surge_level = "ELEVATED"
    elif demand_ratio <= 2.0:
        surge_multiplier = 1.5
        surge_level = "HIGH"
    else:
        surge_multiplier = 2.0
        surge_level = "PEAK"

    return {
        "active_ready_orders": active_ready_orders,
        "available_rider_slots": available_slots,
        "demand_ratio": demand_ratio,
        "surge_multiplier": surge_multiplier,
        "surge_level": surge_level,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }
