import asyncio
import logging
import time
import uuid

import redis
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.redis import get_redis_client
from app.services.dispatch_service import (
    attempt_dispatch_for_order,
    expire_stale_offers,
)
from app.services.outbox_service import (
    DISPATCH_QUEUE_KEY,
    publish_pending_outbox_events,
)

logger = logging.getLogger(__name__)


def run_dispatch_tick(
    db: Session,
    redis_client: redis.Redis,
    *,
    max_jobs: int = 50,
) -> dict[str, int]:
    """Process outbox publishing, offer expirations, and queued dispatch jobs once."""
    published = publish_pending_outbox_events(db, redis_client)
    expired = expire_stale_offers(db)
    if expired:
        published += publish_pending_outbox_events(db, redis_client)

    dispatched = 0
    for _ in range(max_jobs):
        raw_order_id = redis_client.lpop(DISPATCH_QUEUE_KEY)
        if not raw_order_id:
            break
        try:
            order_id = uuid.UUID(str(raw_order_id))
        except ValueError:
            logger.warning("Skipping invalid order ID in dispatch queue: %r", raw_order_id)
            continue

        offer = attempt_dispatch_for_order(db, redis_client, order_id)
        if offer is not None:
            dispatched += 1

    return {
        "published": published,
        "expired": expired,
        "dispatched": dispatched,
    }


async def run_embedded_worker_loop(stop_event: asyncio.Event) -> None:
    """Background asyncio loop used when ENABLE_EMBEDDED_WORKER=true."""
    settings = get_settings()
    redis_client = get_redis_client()

    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                await asyncio.to_thread(run_dispatch_tick, db, redis_client)
        except Exception:
            logger.exception("Error inside embedded dispatch worker tick")

        try:
            await asyncio.wait_for(
                stop_event.wait(),
                timeout=settings.worker_poll_interval_seconds,
            )
        except asyncio.TimeoutError:
            continue


def main() -> None:
    """Standalone worker entrypoint: python -m app.workers.dispatch_worker."""
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    redis_client = get_redis_client()
    logger.info("Starting Tomato Live dispatch worker")

    while True:
        try:
            with SessionLocal() as db:
                run_dispatch_tick(db, redis_client)
        except KeyboardInterrupt:
            logger.info("Dispatch worker stopped")
            break
        except Exception:
            logger.exception("Dispatch worker tick failed")
        time.sleep(settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    main()
