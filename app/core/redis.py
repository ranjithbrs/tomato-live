from functools import lru_cache

import redis

from app.core.config import get_settings


@lru_cache
def get_redis_client() -> redis.Redis:
    """Return a shared Redis client configured from REDIS_URL."""
    settings = get_settings()
    return redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )


def check_redis_connection() -> bool:
    """Ping Redis to confirm connectivity."""
    try:
        return bool(get_redis_client().ping())
    except Exception:
        return False
