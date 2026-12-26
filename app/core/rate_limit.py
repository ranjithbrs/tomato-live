import time
from collections.abc import Callable

import redis
from fastapi import Depends, Request, Response, status

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.redis import get_redis_client
from app.core.security import decode_access_token


def _resolve_actor_key(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        if token:
            try:
                payload = decode_access_token(token)
                return f"user:{payload['sub']}"
            except AppError:
                pass
    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


def check_rate_limit(
    request: Request,
    response: Response,
    redis_client: redis.Redis,
    scope: str,
    limit_per_minute: int,
) -> None:
    """Apply a Redis fixed-window per-minute rate limit, failing open if Redis is unavailable."""
    settings = get_settings()
    if not settings.rate_limit_enabled or limit_per_minute <= 0:
        return

    now_seconds = int(time.time())
    window_minute = now_seconds // 60
    ttl_seconds = max(1, 60 - (now_seconds % 60))
    actor_key = _resolve_actor_key(request)
    redis_key = f"ratelimit:{scope}:{actor_key}:{window_minute}"

    try:
        count = int(redis_client.incr(redis_key))
        if count == 1:
            redis_client.expire(redis_key, 65)
    except Exception:
        # Never block core traffic if Redis rate-limit state is temporarily unreachable.
        return

    remaining = max(0, limit_per_minute - count)
    headers = {
        "X-RateLimit-Limit": str(limit_per_minute),
        "X-RateLimit-Remaining": str(remaining),
    }
    if count > limit_per_minute:
        headers["Retry-After"] = str(ttl_seconds)
    request.state.rate_limit_headers = headers
    response.headers.update(headers)

    if count > limit_per_minute:
        raise AppError(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            code="RATE_LIMITED",
            message="Rate limit exceeded. Please retry shortly.",
            details={"retry_after_seconds": ttl_seconds},
        )


def rate_limit_dependency(
    scope: str,
    *,
    is_auth_route: bool = False,
) -> Callable[[Request, Response, redis.Redis], None]:
    """Create a FastAPI dependency enforcing per-route rate limits."""

    def dependency(
        request: Request,
        response: Response,
        redis_client: redis.Redis = Depends(get_redis_client),
    ) -> None:
        settings = get_settings()
        limit = (
            settings.rate_limit_auth_per_minute
            if is_auth_route
            else settings.rate_limit_api_per_minute
        )
        check_rate_limit(
            request=request,
            response=response,
            redis_client=redis_client,
            scope=scope,
            limit_per_minute=limit,
        )

    return dependency
