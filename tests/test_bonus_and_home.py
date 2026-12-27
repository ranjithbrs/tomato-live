import os
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.core.redis import get_redis_client
from app.main import create_app
from app.models.order import Order, OrderStatus, PaymentStatus
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole


class RateLimitFakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, _key: str, _ttl: int) -> bool:
        return True


@pytest.fixture()
def session_factory(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = create_engine(test_db_url, pool_pre_ping=True)
    else:
        db_file = tmp_path / "bonus_test.db"
        engine = create_engine(
            f"sqlite:///{db_file}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    Base.metadata.create_all(bind=engine)
    try:
        yield TestingSessionLocal
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_database_url_normalizes_postgres_schemes() -> None:
    s1 = Settings(database_url="postgres://u:p@host/db?sslmode=require")
    s2 = Settings(database_url="postgresql://u:p@host/db?sslmode=require")
    s3 = Settings(database_url="postgresql+psycopg://u:p@host/db")

    assert s1.database_url == "postgresql+psycopg://u:p@host/db?sslmode=require"
    assert s2.database_url == "postgresql+psycopg://u:p@host/db?sslmode=require"
    assert s3.database_url == "postgresql+psycopg://u:p@host/db"


def test_home_page_renders_status_portal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    get_settings.cache_clear()
    test_app = create_app()
    try:
        with TestClient(test_app) as client:
            res = client.get("/")
            assert res.status_code == 200
            assert "text/html" in res.headers["content-type"]
            assert "Tomato Live API" in res.text
            assert "/docs" in res.text
            assert client.head("/").status_code == 200
    finally:
        get_settings.cache_clear()


def test_surge_metrics_reflect_demand_ratio(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    get_settings.cache_clear()
    with session_factory() as db:
        cust = User(
            email="surge_c@example.com",
            full_name="Cust",
            password_hash="x",
            role=UserRole.CUSTOMER,
        )
        rest_owner = User(
            email="surge_r@example.com",
            full_name="Rest",
            password_hash="x",
            role=UserRole.RESTAURANT,
        )
        rider_user = User(
            email="surge_d@example.com",
            full_name="Rider",
            password_hash="x",
            role=UserRole.RIDER,
        )
        db.add_all([cust, rest_owner, rider_user])
        db.flush()

        rest = Restaurant(owner_id=rest_owner.id, name="Surge Kitchen", lat=13.08, lng=80.27)
        rider = Rider(user_id=rider_user.id, capacity=1, active_orders_count=0, is_online=True)
        db.add_all([rest, rider])
        db.flush()

        # 3 unassigned READY orders vs 1 available slot => demand_ratio = 3.0 => 2.0x PEAK.
        for _ in range(3):
            db.add(
                Order(
                    customer_id=cust.id,
                    restaurant_id=rest.id,
                    status=OrderStatus.READY,
                    payment_status=PaymentStatus.SUCCEEDED,
                    total=100,
                )
            )
        db.commit()

    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    test_app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(test_app) as client:
            res = client.get("/api/dispatch/surge")
            assert res.status_code == 200
            body = res.json()
            assert body["active_ready_orders"] == 3
            assert body["available_rider_slots"] == 1
            assert body["surge_multiplier"] == 2.0
            assert body["surge_level"] == "PEAK"
    finally:
        get_settings.cache_clear()


def test_auth_rate_limiting_returns_429(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_AUTH_PER_MINUTE", "2")
    get_settings.cache_clear()

    fake_redis = RateLimitFakeRedis()
    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    test_app.dependency_overrides[get_db] = override_get_db
    test_app.dependency_overrides[get_redis_client] = lambda: fake_redis

    try:
        with TestClient(test_app) as client:
            for _ in range(2):
                r = client.post(
                    "/api/auth/login",
                    json={"email": "nobody@example.com", "password": "wrong"},
                )
                assert r.status_code == 401
                assert r.headers["X-RateLimit-Limit"] == "2"

            limited = client.post(
                "/api/auth/login",
                json={"email": "nobody@example.com", "password": "wrong"},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "RATE_LIMITED"
    finally:
        get_settings.cache_clear()
