import math
import os
import uuid
from collections.abc import Generator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.database import Base, get_db
from app.core.redis import get_redis_client
from app.main import create_app
from app.models.rider import Rider
from app.services.location_service import (
    RIDERS_GEO_KEY,
    find_nearby_online_riders,
    get_rider_location,
    is_rider_online,
)


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


class FakePipeline:
    def __init__(self, client: "FakeRedis") -> None:
        self._client = client
        self._ops: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def geoadd(self, key: str, values: tuple[float, float, str]) -> "FakePipeline":
        self._ops.append(("geoadd", (key, values), {}))
        return self

    def setex(self, key: str, ttl: int, value: str) -> "FakePipeline":
        self._ops.append(("setex", (key, ttl, value), {}))
        return self

    def hset(self, key: str, mapping: dict[str, str]) -> "FakePipeline":
        self._ops.append(("hset", (key,), {"mapping": mapping}))
        return self

    def expire(self, key: str, ttl: int) -> "FakePipeline":
        self._ops.append(("expire", (key, ttl), {}))
        return self

    def exists(self, key: str) -> "FakePipeline":
        self._ops.append(("exists", (key,), {}))
        return self

    def execute(self) -> list[Any]:
        results = []
        for method_name, args, kwargs in self._ops:
            results.append(getattr(self._client, method_name)(*args, **kwargs))
        self._ops.clear()
        return results


class FakeRedis:
    """In-memory Redis subset supporting GEO, hashes, TTLs, and pipelines."""

    def __init__(self) -> None:
        self.now: float = 1_700_000_000.0
        self._geo: dict[str, dict[str, tuple[float, float]]] = {}
        self._kv: dict[str, str] = {}
        self._hashes: dict[str, dict[str, str]] = {}
        self._expiries: dict[str, float] = {}

    def advance_time(self, seconds: float) -> None:
        self.now += seconds

    def _purge_if_expired(self, key: str) -> None:
        exp = self._expiries.get(key)
        if exp is not None and self.now >= exp:
            self._expiries.pop(key, None)
            self._kv.pop(key, None)
            self._hashes.pop(key, None)

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)

    def geoadd(self, key: str, values: tuple[float, float, str]) -> int:
        lng, lat, member = values
        self._geo.setdefault(key, {})[member] = (float(lng), float(lat))
        return 1

    def geosearch(
        self,
        key: str,
        longitude: float,
        latitude: float,
        radius: float,
        unit: str = "km",
        sort: str = "ASC",
        count: int | None = None,
        withdist: bool = False,
    ) -> list[Any]:
        members = self._geo.get(key, {})
        matches: list[tuple[str, float]] = []
        for member, (lng, lat) in members.items():
            dist = _haversine_km(latitude, longitude, lat, lng)
            if dist <= radius:
                matches.append((member, dist))
        matches.sort(key=lambda item: item[1], reverse=(sort == "DESC"))
        if count is not None:
            matches = matches[:count]
        if withdist:
            return matches
        return [member for member, _ in matches]

    def zrem(self, key: str, *members: str) -> int:
        removed = 0
        geo_map = self._geo.get(key, {})
        for member in members:
            if member in geo_map:
                del geo_map[member]
                removed += 1
        return removed

    def setex(self, key: str, ttl: int, value: str) -> bool:
        self._kv[key] = value
        self._expiries[key] = self.now + ttl
        return True

    def hset(self, key: str, mapping: dict[str, str]) -> int:
        self._purge_if_expired(key)
        bucket = self._hashes.setdefault(key, {})
        bucket.update(mapping)
        return len(mapping)

    def hgetall(self, key: str) -> dict[str, str]:
        self._purge_if_expired(key)
        return dict(self._hashes.get(key, {}))

    def expire(self, key: str, ttl: int) -> bool:
        self._expiries[key] = self.now + ttl
        return True

    def exists(self, key: str) -> int:
        self._purge_if_expired(key)
        return int(key in self._kv or key in self._hashes or key in self._geo)


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = create_engine(test_db_url, pool_pre_ping=True)
    else:
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    Base.metadata.create_all(bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture()
def client(
    db_session: Session, fake_redis: FakeRedis
) -> Generator[TestClient, None, None]:
    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_get_redis() -> FakeRedis:
        return fake_redis

    test_app.dependency_overrides[get_db] = override_get_db
    test_app.dependency_overrides[get_redis_client] = override_get_redis
    with TestClient(test_app) as test_client:
        yield test_client


def _create_rider_actor(
    client: TestClient, email: str, capacity: int = 2
) -> tuple[str, str]:
    reg = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "full_name": "Rider Actor",
            "password": "StrongPassword123",
            "role": "RIDER",
        },
    )
    assert reg.status_code == 201
    token = client.post(
        "/api/auth/login",
        json={"email": email, "password": "StrongPassword123"},
    ).json()["access_token"]

    rider_res = client.post(
        "/api/riders",
        headers={"Authorization": f"Bearer {token}"},
        json={"capacity": capacity},
    )
    assert rider_res.status_code == 201
    return rider_res.json()["id"], token


def test_valid_gps_update_stores_redis_geo_and_syncs_rider(
    client: TestClient, db_session: Session, fake_redis: FakeRedis
) -> None:
    rider_id, token = _create_rider_actor(client, "gps1@example.com")

    res = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": 13.0827, "lng": 80.2707},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["rider_id"] == rider_id
    assert body["is_online"] is True
    assert body["lat"] == 13.0827
    assert body["lng"] == 80.2707

    cached = get_rider_location(fake_redis, rider_id)
    assert cached is not None
    assert cached["is_online"] is True
    assert cached["lat"] == 13.0827

    rider_row = db_session.get(Rider, uuid.UUID(rider_id))
    assert rider_row is not None
    assert rider_row.is_online is True
    assert rider_row.last_seen_at is not None


def test_invalid_coordinates_and_cross_rider_updates_rejected(
    client: TestClient,
) -> None:
    rider1_id, rider1_token = _create_rider_actor(client, "gps2a@example.com")
    _, rider2_token = _create_rider_actor(client, "gps2b@example.com")

    bad_lat = client.post(
        f"/api/riders/{rider1_id}/location",
        headers={"Authorization": f"Bearer {rider1_token}"},
        json={"lat": 95.0, "lng": 80.27},
    )
    assert bad_lat.status_code == 422
    assert bad_lat.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_lng = client.post(
        f"/api/riders/{rider1_id}/location",
        headers={"Authorization": f"Bearer {rider1_token}"},
        json={"lat": 13.08, "lng": 200.0},
    )
    assert bad_lng.status_code == 422

    forbidden = client.post(
        f"/api/riders/{rider1_id}/location",
        headers={"Authorization": f"Bearer {rider2_token}"},
        json={"lat": 13.08, "lng": 80.27},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"


def test_nearby_query_orders_by_distance_and_excludes_offline_riders(
    client: TestClient, fake_redis: FakeRedis
) -> None:
    near_id, near_token = _create_rider_actor(client, "near@example.com")
    far_id, far_token = _create_rider_actor(client, "far@example.com")

    # Restaurant at (13.0827, 80.2707): near rider ~0.3 km away, far rider ~2.5 km away.
    assert (
        client.post(
            f"/api/riders/{near_id}/location",
            headers={"Authorization": f"Bearer {near_token}"},
            json={"lat": 13.0850, "lng": 80.2720},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/riders/{far_id}/location",
            headers={"Authorization": f"Bearer {far_token}"},
            json={"lat": 13.1050, "lng": 80.2707},
        ).status_code
        == 200
    )

    nearby = find_nearby_online_riders(fake_redis, lat=13.0827, lng=80.2707, radius_km=5.0)
    assert [r_id for r_id, _ in nearby] == [uuid.UUID(near_id), uuid.UUID(far_id)]

    # Advance 40s, refresh only the far rider, then advance 25s (65s silent for near rider).
    fake_redis.advance_time(40)
    assert (
        client.post(
            f"/api/riders/{far_id}/location",
            headers={"Authorization": f"Bearer {far_token}"},
            json={"lat": 13.1040, "lng": 80.2707},
        ).status_code
        == 200
    )
    fake_redis.advance_time(25)

    assert is_rider_online(fake_redis, near_id) is False
    assert is_rider_online(fake_redis, far_id) is True

    after_timeout = find_nearby_online_riders(
        fake_redis, lat=13.0827, lng=80.2707, radius_km=5.0
    )
    assert [r_id for r_id, _ in after_timeout] == [uuid.UUID(far_id)]
    assert near_id not in fake_redis._geo.get(RIDERS_GEO_KEY, {})
