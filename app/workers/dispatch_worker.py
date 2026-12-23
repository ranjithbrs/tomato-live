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

_worker_loop: asyncio.AbstractEventLoop | None = None
_wake_event: asyncio.Event | None = None


def notify_dispatch_worker() -> None:
    """Wake the embedded dispatch worker immediately when new work is queued."""
    if _worker_loop is not None and _wake_event is not None:
        try:
            _worker_loop.call_soon_threadsafe(_wake_event.set)
        except RuntimeError:
            pass


def run_dispatch_tick(
    db: Session,
    redis_client: redis.Redis,
    *,
    max_jobs: int = 200,
    check_queue: bool = True,
) -> dict[str, int]:
    """Process outbox publishing, offer expirations, and queued dispatch jobs once."""
    published = publish_pending_outbox_events(db, redis_client)
    expired = expire_stale_offers(db)
    if expired:
        published += publish_pending_outbox_events(db, redis_client)

    dispatched = 0
    if check_queue or published > 0:
        for _ in range(max_jobs):
            raw_order_id = redis_client.lpop(DISPATCH_QUEUE_KEY)
            if not raw_order_id:
                break
            try:
                order_id = uuid.UUID(str(raw_order_id))
            except ValueError:
                logger.warning(
                    "Skipping invalid order ID in dispatch queue: %r", raw_order_id
                )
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
    global _worker_loop, _wake_event
    settings = get_settings()
    redis_client = get_redis_client()
    _worker_loop = asyncio.get_running_loop()
    _wake_event = asyncio.Event()
    idle_cycles = 0

    try:
        while not stop_event.is_set():
            woken = _wake_event.is_set()
            _wake_event.clear()

            # Check Redis queue when woken or every 5 idle cycles to stay friendly to free Redis quotas.
            should_check_queue = woken or (idle_cycles % 5 == 0)
            stats = {"published": 0, "expired": 0, "dispatched": 0}
            try:
                with SessionLocal() as db:
                    stats = await asyncio.to_thread(
                        run_dispatch_tick,
                        db,
                        redis_client,
                        check_queue=should_check_queue,
                    )
                if stats["published"] or stats["dispatched"] or stats["expired"]:
                    idle_cycles = 0
                else:
                    idle_cycles += 1
            except Exception:
                logger.exception("Error inside embedded dispatch worker tick")
                idle_cycles += 1

            wait_timeout = (
                0.05
                if stats["dispatched"] >= 50 or stats["published"] >= 100
                else settings.worker_poll_interval_seconds
            )
            stop_wait = asyncio.create_task(stop_event.wait())
            wake_wait = asyncio.create_task(_wake_event.wait())
            try:
                await asyncio.wait(
                    {stop_wait, wake_wait},
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for pending_task in (stop_wait, wake_wait):
                    if not pending_task.done():
                        pending_task.cancel()
    finally:
        _worker_loop = None
        _wake_event = None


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
