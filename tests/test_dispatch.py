import hashlib
import hmac
import json
import math
import os
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.redis import get_redis_client
from app.main import create_app
from app.models.dispatch import DispatchOffer, DispatchOfferStatus
from app.models.order import Order
from app.models.rider import Rider
from app.models.user import User
from app.services.dispatch_service import (
    accept_offer,
    attempt_dispatch_for_order,
    expire_stale_offers,
)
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


@pytest.fixture()
def session_factory(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = create_engine(test_db_url, pool_pre_ping=True)
    else:
        db_file = tmp_path / "dispatch_test.db"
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


@pytest.fixture()
def client(
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", TEST_WEBHOOK_SECRET)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    get_settings.cache_clear()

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
    try:
        with TestClient(test_app) as test_client:
            yield test_client
    finally:
        get_settings.cache_clear()


def _register_and_login(client: TestClient, email: str, role: str) -> tuple[str, str]:
    reg = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "full_name": email.split("@")[0],
            "password": "StrongPassword123",
            "role": role,
        },
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "StrongPassword123"},
    )
    assert login.status_code == 200
    return reg.json()["id"], login.json()["access_token"]


def _create_rider_with_location(
    client: TestClient,
    email: str,
    lat: float,
    lng: float,
    capacity: int = 2,
) -> tuple[str, str, str]:
    user_id, token = _register_and_login(client, email, "RIDER")
    rider_res = client.post(
        "/api/riders",
        headers={"Authorization": f"Bearer {token}"},
        json={"capacity": capacity},
    )
    assert rider_res.status_code == 201
    rider_id = rider_res.json()["id"]

    loc_res = client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {token}"},
        json={"lat": lat, "lng": lng},
    )
    assert loc_res.status_code == 200
    return rider_id, user_id, token


def _create_ready_order(
    client: TestClient,
    rest_token: str,
    restaurant_id: str,
    cust_token: str,
    event_id: str,
) -> str:
    order_res = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Biryani", "quantity": 1, "unit_price": 200}],
        },
    )
    assert order_res.status_code == 201
    order_id = order_res.json()["id"]

    raw_body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 200.0},
        }
    ).encode("utf-8")
    ts = int(time.time())
    digest = hmac.new(
        TEST_WEBHOOK_SECRET.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    pay_res = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": f"t={ts},v1={digest}",
        },
    )
    assert pay_res.status_code == 200

    assert (
        client.post(
            f"/api/orders/{order_id}/status",
            headers={"Authorization": f"Bearer {rest_token}"},
            json={"status": "ACCEPTED"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/orders/{order_id}/status",
            headers={"Authorization": f"Bearer {rest_token}"},
            json={"status": "READY"},
        ).status_code
        == 200
    )
    return order_id


def test_nearest_rider_dispatch_accept_and_capacity_release(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "drest1@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Dispatch Grill", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]
    _, cust_token = _register_and_login(client, "dcust1@example.com", "CUSTOMER")

    near_id, _, near_token = _create_rider_with_location(
        client, "dnear@example.com", 13.0835, 80.2710, capacity=1
    )
    far_id, _, far_token = _create_rider_with_location(
        client, "dfar@example.com", 13.0950, 80.2750, capacity=1
    )

    order1_id = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_d1")
    with session_factory() as db:
        stats = run_dispatch_tick(db, fake_redis)
        assert stats["dispatched"] == 1

    # Nearest rider sees the offer in exact contract format.
    offers_res = client.get(
        f"/api/riders/{near_id}/offers",
        headers={"Authorization": f"Bearer {near_token}"},
    )
    assert offers_res.status_code == 200
    offers = offers_res.json()["offers"]
    assert len(offers) == 1
    assert offers[0]["order_id"] == order1_id
    offer1_id = offers[0]["offer_id"]

    # Rider 1 accepts -> reserves capacity (1/1).
    acc_res = client.post(
        f"/api/riders/{near_id}/offers/{offer1_id}/accept",
        headers={"Authorization": f"Bearer {near_token}"},
    )
    assert acc_res.status_code == 200
    assert acc_res.json()["status"] == "ACCEPTED"

    # Duplicate acceptance is rejected.
    dup_res = client.post(
        f"/api/riders/{near_id}/offers/{offer1_id}/accept",
        headers={"Authorization": f"Bearer {near_token}"},
    )
    assert dup_res.status_code == 409
    assert dup_res.json()["error"]["code"] == "OFFER_NOT_PENDING"

    # Order 2 becomes READY -> skips full near_id and offers to far_id.
    order2_id = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_d2")
    with session_factory() as db:
        stats = run_dispatch_tick(db, fake_redis)
        assert stats["dispatched"] == 1

    far_offers = client.get(
        f"/api/riders/{far_id}/offers",
        headers={"Authorization": f"Bearer {far_token}"},
    ).json()["offers"]
    assert len(far_offers) == 1
    assert far_offers[0]["order_id"] == order2_id

    # Delivering order 1 frees Rider 1's capacity back to 0.
    assert (
        client.post(
            f"/api/orders/{order1_id}/status",
            headers={"Authorization": f"Bearer {near_token}"},
            json={"status": "PICKED_UP"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/orders/{order1_id}/status",
            headers={"Authorization": f"Bearer {near_token}"},
            json={"status": "DELIVERED"},
        ).status_code
        == 200
    )
    with session_factory() as db:
        rider1 = db.get(Rider, uuid.UUID(near_id))
        assert rider1 is not None
        assert rider1.active_orders_count == 0


def test_offer_expiry_rejects_late_accept_and_falls_back_to_next_rider(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "drest2@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Expiry Diner", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]
    _, cust_token = _register_and_login(client, "dcust2@example.com", "CUSTOMER")

    r1_id, _, r1_token = _create_rider_with_location(
        client, "exp1@example.com", 13.0830, 80.2708
    )
    r2_id, _, r2_token = _create_rider_with_location(
        client, "exp2@example.com", 13.0900, 80.2720
    )

    order_id = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_exp")
    with session_factory() as db:
        run_dispatch_tick(db, fake_redis)

    r1_offers = client.get(
        f"/api/riders/{r1_id}/offers",
        headers={"Authorization": f"Bearer {r1_token}"},
    ).json()["offers"]
    assert len(r1_offers) == 1
    expired_offer_id = r1_offers[0]["offer_id"]

    # Force offer deadline into the past (> 30s timeout).
    with session_factory() as db:
        offer = db.get(DispatchOffer, uuid.UUID(expired_offer_id))
        assert offer is not None
        offer.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    # Late acceptance must fail with 409 OFFER_EXPIRED and trigger re-dispatch.
    late = client.post(
        f"/api/riders/{r1_id}/offers/{expired_offer_id}/accept",
        headers={"Authorization": f"Bearer {r1_token}"},
    )
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "OFFER_EXPIRED"

    with session_factory() as db:
        expire_stale_offers(db)
        run_dispatch_tick(db, fake_redis)

    r2_offers = client.get(
        f"/api/riders/{r2_id}/offers",
        headers={"Authorization": f"Bearer {r2_token}"},
    ).json()["offers"]
    assert len(r2_offers) == 1
    assert r2_offers[0]["order_id"] == order_id


def test_concurrent_dispatch_creates_single_pending_offer(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "drest3@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Race Kitchen", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]
    _, cust_token = _register_and_login(client, "dcust3@example.com", "CUSTOMER")
    _create_rider_with_location(client, "race_r1@example.com", 13.0830, 80.2708)

    order_id = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_race1")

    def worker_attempt() -> str | None:
        with session_factory() as db:
            offer = attempt_dispatch_for_order(db, fake_redis, uuid.UUID(order_id))
            return str(offer.id) if offer is not None else None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: worker_attempt(), range(4)))

    created_ids = [item for item in results if item is not None]
    assert len(created_ids) == 1

    with session_factory() as db:
        pending = db.scalars(
            select(DispatchOffer).where(
                DispatchOffer.order_id == uuid.UUID(order_id),
                DispatchOffer.status == DispatchOfferStatus.PENDING,
            )
        ).all()
        assert len(pending) == 1


def test_concurrent_accept_never_exceeds_rider_capacity(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "drest4@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Cap Kitchen", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]
    _, cust_token = _register_and_login(client, "dcust4@example.com", "CUSTOMER")

    rider_id, rider_user_id, _ = _create_rider_with_location(
        client, "cap_r@example.com", 13.0830, 80.2708, capacity=1
    )

    order_a = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_cap_a")
    order_b = _create_ready_order(client, rest_token, rest_id, cust_token, "evt_cap_b")

    # Create two competing PENDING offers for the same capacity=1 rider.
    with session_factory() as db:
        future = datetime.now(timezone.utc) + timedelta(seconds=30)
        offer_a = DispatchOffer(
            order_id=uuid.UUID(order_a),
            rider_id=uuid.UUID(rider_id),
            status=DispatchOfferStatus.PENDING,
            expires_at=future,
        )
        offer_b = DispatchOffer(
            order_id=uuid.UUID(order_b),
            rider_id=uuid.UUID(rider_id),
            status=DispatchOfferStatus.PENDING,
            expires_at=future,
        )
        db.add_all([offer_a, offer_b])
        db.commit()
        offer_a_id = offer_a.id
        offer_b_id = offer_b.id

    def try_accept(target_offer_id: uuid.UUID) -> bool:
        with session_factory() as db:
            user = db.get(User, uuid.UUID(rider_user_id))
            assert user is not None
            try:
                accept_offer(db, uuid.UUID(rider_id), target_offer_id, user)
                return True
            except Exception:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(try_accept, [offer_a_id, offer_b_id]))

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 1

    with session_factory() as db:
        rider = db.get(Rider, uuid.UUID(rider_id))
        assert rider is not None
        assert rider.active_orders_count == 1
        assigned_orders = db.scalars(
            select(Order).where(Order.assigned_rider_id == rider.id)
        ).all()
        assert len(assigned_orders) == 1
