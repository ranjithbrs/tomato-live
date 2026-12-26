from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Tomato Live"
    app_env: str = "development"
    debug: bool = True

    database_url: str = "postgresql+psycopg://tomato:tomato@localhost:5432/tomato_live"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret_key: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 1440

    payment_webhook_secret: str = ""
    payment_webhook_tolerance_seconds: int = 300

    rider_offline_seconds: int = 60
    rider_db_sync_interval_seconds: int = 30

    dispatch_radius_km: float = 5.0
    offer_expiry_seconds: int = 30
    enable_embedded_worker: bool = False
    worker_poll_interval_seconds: float = 1.0

    average_rider_speed_kmh: float = 25.0
    sse_keepalive_seconds: float = 15.0

    enable_eval_endpoints: bool = False

    rate_limit_enabled: bool = True
    rate_limit_auth_per_minute: int = 60
    rate_limit_api_per_minute: int = 300

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_postgres_driver(cls, value: object) -> object:
        """Ensure standard postgres:// or postgresql:// URLs use psycopg v3."""
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if cleaned.startswith("postgres://"):
            return "postgresql+psycopg://" + cleaned[len("postgres://") :]
        if cleaned.startswith("postgresql://"):
            return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
        return cleaned


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
