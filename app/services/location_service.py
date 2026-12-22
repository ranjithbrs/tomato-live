import uuid
from datetime import datetime
from typing import Any

import redis

from app.core.config import get_settings

RIDERS_GEO_KEY = "riders:geo"


def rider_heartbeat_key(rider_id: uuid.UUID | str) -> str:
    """Redis key tracking whether a rider has pinged within the offline window."""
    return f"rider:heartbeat:{rider_id}"


def rider_meta_key(rider_id: uuid.UUID | str) -> str:
    """Redis hash storing a rider's latest coordinates and timestamp."""
    return f"rider:meta:{rider_id}"


def update_rider_location(
    redis_client: redis.Redis,
    rider_id: uuid.UUID,
    lat: float,
    lng: float,
    now_utc: datetime,
) -> None:
    """Store rider coordinates in Redis GEO and refresh their 60s online heartbeat."""
    settings = get_settings()
    rider_key = str(rider_id)
    ttl_seconds = settings.rider_offline_seconds

    pipe = redis_client.pipeline()
    pipe.geoadd(RIDERS_GEO_KEY, (lng, lat, rider_key))
    pipe.setex(rider_heartbeat_key(rider_key), ttl_seconds, str(int(now_utc.timestamp())))
    pipe.hset(
        rider_meta_key(rider_key),
        mapping={
            "lat": str(lat),
            "lng": str(lng),
            "last_seen_at": now_utc.isoformat(),
        },
    )
    pipe.expire(rider_meta_key(rider_key), max(ttl_seconds * 10, 600))
    pipe.execute()


def is_rider_online(redis_client: redis.Redis, rider_id: uuid.UUID | str) -> bool:
    """Return True if the rider's heartbeat key has not expired."""
    return bool(redis_client.exists(rider_heartbeat_key(rider_id)))


def get_rider_location(
    redis_client: redis.Redis,
    rider_id: uuid.UUID | str,
) -> dict[str, Any] | None:
    """Retrieve a rider's cached location and online status from Redis."""
    meta = redis_client.hgetall(rider_meta_key(rider_id))
    if not meta or "lat" not in meta or "lng" not in meta:
        return None
    return {
        "lat": float(meta["lat"]),
        "lng": float(meta["lng"]),
        "last_seen_at": meta.get("last_seen_at"),
        "is_online": is_rider_online(redis_client, rider_id),
    }


def find_nearby_online_riders(
    redis_client: redis.Redis,
    lat: float,
    lng: float,
    radius_km: float = 5.0,
    count: int = 20,
) -> list[tuple[uuid.UUID, float]]:
    """Query nearest riders via Redis GEO and filter out offline riders (>60s silent)."""
    raw_candidates = redis_client.geosearch(
        RIDERS_GEO_KEY,
        longitude=lng,
        latitude=lat,
        radius=radius_km,
        unit="km",
        sort="ASC",
        count=count,
        withdist=True,
    )
    if not raw_candidates:
        return []

    pipe = redis_client.pipeline()
    for member, _distance in raw_candidates:
        pipe.exists(rider_heartbeat_key(str(member)))
    alive_flags = pipe.execute()

    online_riders: list[tuple[uuid.UUID, float]] = []
    stale_members: list[str] = []

    for (member, distance), alive in zip(raw_candidates, alive_flags):
        member_str = str(member)
        if not alive:
            stale_members.append(member_str)
            continue
        try:
            online_riders.append((uuid.UUID(member_str), float(distance)))
        except ValueError:
            stale_members.append(member_str)

    if stale_members:
        redis_client.zrem(RIDERS_GEO_KEY, *stale_members)

    return online_riders
