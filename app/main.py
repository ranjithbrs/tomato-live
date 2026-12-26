import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.api.auth import router as auth_router
from app.api.dispatch import router as dispatch_router
from app.api.eval import router as eval_router
from app.api.health import router as health_router
from app.api.home import router as home_router
from app.api.orders import router as orders_router
from app.api.payments import router as payments_router
from app.api.restaurants import router as restaurants_router
from app.api.riders import router as riders_router
from app.api.support import router as support_router
from app.api.tracking import router as tracking_router
from app.core.config import get_settings
from app.core.errors import register_exception_handlers
from app.workers.dispatch_worker import run_embedded_worker_loop


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Optionally run the async dispatch worker inside the app process."""
    settings = get_settings()
    stop_event: asyncio.Event | None = None
    worker_task: asyncio.Task[None] | None = None

    if settings.enable_embedded_worker:
        stop_event = asyncio.Event()
        worker_task = asyncio.create_task(run_embedded_worker_loop(stop_event))

    try:
        yield
    finally:
        if stop_event is not None and worker_task is not None:
            stop_event.set()
            await worker_task


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Food ordering, automatic rider dispatch, and real-time delivery tracking API.",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    register_exception_handlers(app)

    @app.middleware("http")
    async def attach_rate_limit_headers(request: Request, call_next):
        response = await call_next(request)
        headers = getattr(request.state, "rate_limit_headers", None)
        if headers:
            response.headers.update(headers)
        return response

    app.include_router(home_router)
    app.include_router(health_router)
    app.include_router(dispatch_router)
    app.include_router(auth_router)
    app.include_router(restaurants_router)
    app.include_router(orders_router)
    app.include_router(payments_router)
    app.include_router(riders_router)
    app.include_router(tracking_router)
    app.include_router(support_router)
    app.include_router(eval_router)
    return app


app = create_app()
