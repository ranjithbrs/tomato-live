import math
from typing import Any

import redis

from app.core.config import get_settings
from app.models.order import Order, OrderStatus
from app.services.location_service import get_rider_location


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    earth_radius_km = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lng / 2) ** 2
    )
    return 2.0 * earth_radius_km * math.asin(math.sqrt(a))


def compute_order_eta(
    order: Order,
    redis_client: redis.Redis,
) -> dict[str, Any]:
    """Compute an estimated delivery time from live rider and destination coordinates."""
    if order.status == OrderStatus.DELIVERED:
        return {
            "eta_minutes": 0,
            "distance_km": 0.0,
            "is_estimate": True,
            "basis": "delivered",
        }

    if order.status == OrderStatus.CANCELLED:
        return {
            "eta_minutes": None,
            "distance_km": None,
            "is_estimate": True,
            "basis": "cancelled",
        }

    if order.assigned_rider_id is None:
        return {
            "eta_minutes": None,
            "distance_km": None,
            "is_estimate": True,
            "basis": "rider_unassigned",
        }

    rider_loc = get_rider_location(redis_client, order.assigned_rider_id)
    if rider_loc is None:
        return {
            "eta_minutes": None,
            "distance_km": None,
            "is_estimate": True,
            "basis": "rider_location_unavailable",
        }

    if order.delivery_lat is None or order.delivery_lng is None:
        return {
            "eta_minutes": None,
            "distance_km": None,
            "is_estimate": True,
            "basis": "destination_unavailable",
        }

    rider_lat = float(rider_loc["lat"])
    rider_lng = float(rider_loc["lng"])
    settings = get_settings()
    speed_kmh = max(settings.average_rider_speed_kmh, 1.0)

    if order.status == OrderStatus.PICKED_UP:
        total_km = haversine_km(
            rider_lat, rider_lng, order.delivery_lat, order.delivery_lng
        )
        basis = "estimated_from_rider_to_customer"
    else:
        to_restaurant = haversine_km(
            rider_lat, rider_lng, order.restaurant.lat, order.restaurant.lng
        )
        to_customer = haversine_km(
            order.restaurant.lat,
            order.restaurant.lng,
            order.delivery_lat,
            order.delivery_lng,
        )
        total_km = to_restaurant + to_customer
        basis = "estimated_from_rider_via_restaurant_to_customer"

    eta_minutes = max(1, math.ceil((total_km / speed_kmh) * 60.0))
    return {
        "eta_minutes": eta_minutes,
        "distance_km": round(total_km, 2),
        "is_estimate": True,
        "basis": basis,
    }
