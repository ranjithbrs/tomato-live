import hashlib
import hmac
import json
import math
import os
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.redis import get_redis_client
from app.main import create_app
from app.workers.dispatch_worker import run_dispatch_tick

TEST_WEBHOOK_SECRET = "whsec_aiopen_r2_test"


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
    def __init__(self) -> None:
        self.now: float = 1_700_000_000.0
        self._geo: dict[str, dict[str, tuple[float, float]]] = {}
        self._kv: dict[str, str] = {}
        self._hashes: dict[str, dict[str, str]] = {}
        self._expiries: dict[str, float] = {}
        self._lists: dict[str, list[str]] = {}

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
        return matches if withdist else [m for m, _ in matches]

    def zrem(self, key: str, *members: str) -> int:
        geo_map = self._geo.get(key, {})
        removed = 0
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
        self._hashes.setdefault(key, {}).update(mapping)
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

    def rpush(self, key: str, *values: str) -> int:
        bucket = self._lists.setdefault(key, [])
        bucket.extend(values)
        return len(bucket)

    def lpop(self, key: str) -> str | None:
        bucket = self._lists.get(key, [])
        if not bucket:
            return None
        return bucket.pop(0)

    def publish(self, _channel: str, _message: str) -> int:
        return 0


@pytest.fixture()
def session_factory(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = create_engine(test_db_url, pool_pre_ping=True)
    else:
        db_file = tmp_path / "eval_test.db"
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


@pytest.fixture()
def fake_redis() -> FakeRedis:
    return FakeRedis()


def _make_client(
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> TestClient:
    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def override_get_redis() -> FakeRedis:
        return fake_redis

    test_app.dependency_overrides[get_db] = override_get_db
    test_app.dependency_overrides[get_redis_client] = override_get_redis
    return TestClient(test_app)


def test_eval_actors_disabled_by_default(
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_EVAL_ENDPOINTS", "false")
    get_settings.cache_clear()

    try:
        with _make_client(session_factory, fake_redis) as client:
            res = client.post(
                "/api/eval/actors",
                json={
                    "riders": 2,
                    "restaurants": 1,
                    "customers": 2,
                    "near": {"lat": 13.0827, "lng": 80.2707},
                    "rider_capacity": 2,
                },
            )
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "EVAL_DISABLED"
    finally:
        get_settings.cache_clear()


def test_eval_actors_end_to_end_contract(
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_EVAL_ENDPOINTS", "true")
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", TEST_WEBHOOK_SECRET)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    get_settings.cache_clear()

    try:
        with _make_client(session_factory, fake_redis) as client:
            actors_res = client.post(
                "/api/eval/actors",
                json={
                    "riders": 3,
                    "restaurants": 2,
                    "customers": 4,
                    "near": {"lat": 13.0827, "lng": 80.2707},
                    "rider_capacity": 2,
                },
            )
            assert actors_res.status_code == 201
            actors = actors_res.json()
            assert len(actors["riders"]) == 3
            assert len(actors["restaurants"]) == 2
            assert len(actors["customers"]) == 4
            assert actors["riders"][0]["capacity"] == 2

            customer = actors["customers"][0]
            restaurant = actors["restaurants"][0]

            order_res = client.post(
                "/api/orders",
                headers={
                    "Authorization": f"Bearer {customer['token']}",
                    "Idempotency-Key": "eval-e2e-1",
                },
                json={
                    "restaurant_id": restaurant["id"],
                    "items": [{"name": "Thali", "quantity": 1, "unit_price": 180}],
                    "delivery_lat": 13.0910,
                    "delivery_lng": 80.2790,
                },
            )
            assert order_res.status_code == 201
            order = order_res.json()
            order_id = order["id"]

            raw_body = json.dumps(
                {
                    "id": "evt_eval_e2e_1",
                    "type": "payment.succeeded",
                    "data": {"order_id": order_id, "amount": order["total"]},
                }
            ).encode("utf-8")
            ts = int(time.time())
            sig = hmac.new(
                TEST_WEBHOOK_SECRET.encode("utf-8"),
                f"{ts}.".encode("utf-8") + raw_body,
                hashlib.sha256,
            ).hexdigest()
            pay_res = client.post(
                "/api/payments/webhook",
                content=raw_body,
                headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
            )
            assert pay_res.status_code == 200

            for st in ("ACCEPTED", "READY"):
                assert (
                    client.post(
                        f"/api/orders/{order_id}/status",
                        headers={"Authorization": f"Bearer {restaurant['token']}"},
                        json={"status": st},
                    ).status_code
                    == 200
                )

            with session_factory() as db:
                stats = run_dispatch_tick(db, fake_redis)
                assert stats["dispatched"] == 1

            accepted_rider = None
            for rider in actors["riders"]:
                offers = client.get(
                    f"/api/riders/{rider['id']}/offers",
                    headers={"Authorization": f"Bearer {rider['token']}"},
                ).json()["offers"]
                if offers:
                    acc = client.post(
                        f"/api/riders/{rider['id']}/offers/{offers[0]['offer_id']}/accept",
                        headers={"Authorization": f"Bearer {rider['token']}"},
                    )
                    assert acc.status_code == 200
                    accepted_rider = rider
                    break

            assert accepted_rider is not None

            sup = client.post(
                "/api/support/ask",
                headers={"Authorization": f"Bearer {customer['token']}"},
                json={"order_id": order_id, "question": "Where is my order?"},
            )
            assert sup.status_code == 200
            assert sup.json()["data"]["order_status"]["status"] == "READY"
            assert sup.json()["data"]["eta"]["eta_minutes"] >= 1
    finally:
        get_settings.cache_clear()
