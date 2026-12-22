from fastapi import FastAPI

from app.api.health import router as health_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Food ordering, automatic rider dispatch, and real-time delivery tracking API.",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    app.include_router(health_router)
    return app


app = create_app()
