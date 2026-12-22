import hashlib
import hmac
import json
import math
import os
import queue
import threading
import time
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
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
from app.models.order import Order
from app.services.dispatch_service import accept_offer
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


class FakePubSub:
    def __init__(self, client: "FakeRedis") -> None:
        self._client = client
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._channels: set[str] = set()

    def subscribe(self, channel: str) -> None:
        self._channels.add(channel)
        self._client._register_pubsub(channel, self._queue)

    def unsubscribe(self, channel: str) -> None:
        self._channels.discard(channel)
        self._client._unregister_pubsub(channel, self._queue)

    def get_message(
        self,
        ignore_subscribe_messages: bool = True,
        timeout: float = 0.0,
    ) -> dict[str, Any] | None:
        try:
            return self._queue.get(timeout=timeout if timeout > 0 else 0.01)
        except queue.Empty:
            return None

    def close(self) -> None:
        for channel in list(self._channels):
            self.unsubscribe(channel)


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
        self._subscribers: dict[str, list[queue.Queue[dict[str, Any]]]] = {}
        self._lock = threading.Lock()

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

    def _register_pubsub(
        self, channel: str, q: queue.Queue[dict[str, Any]]
    ) -> None:
        with self._lock:
            self._subscribers.setdefault(channel, []).append(q)

    def _unregister_pubsub(
        self, channel: str, q: queue.Queue[dict[str, Any]]
    ) -> None:
        with self._lock:
            subs = self._subscribers.get(channel, [])
            if q in subs:
                subs.remove(q)

    def publish(self, channel: str, message: str) -> int:
        with self._lock:
            subs = list(self._subscribers.get(channel, []))
        for q in subs:
            q.put({"type": "message", "channel": channel, "data": message})
        return len(subs)

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self)


@pytest.fixture()
def session_factory(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if test_db_url:
        engine = create_engine(test_db_url, pool_pre_ping=True)
    else:
        db_file = tmp_path / "tracking_support_test.db"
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


def _pay_order(client: TestClient, order_id: str, amount: float, event_id: str) -> None:
    raw_body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": amount},
        }
    ).encode("utf-8")
    ts = int(time.time())
    sig = hmac.new(
        TEST_WEBHOOK_SECRET.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    res = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
    )
    assert res.status_code == 200


def _parse_sse_events(lines: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    current_event: str | None = None
    for line in lines:
        if line.startswith("event: "):
            current_event = line.removeprefix("event: ").strip()
        elif line.startswith("data: ") and current_event is not None:
            events.append((current_event, json.loads(line.removeprefix("data: "))))
            current_event = None
    return events


def test_tracking_authorization_and_sse_live_updates(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "trest@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Track Kitchen", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]

    _, cust_token = _register_and_login(client, "tcust@example.com", "CUSTOMER")
    _, other_cust_token = _register_and_login(client, "other@example.com", "CUSTOMER")

    order_id = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": rest_id,
            "items": [{"name": "Dosa", "quantity": 1, "unit_price": 120}],
            "delivery_lat": 13.1000,
            "delivery_lng": 80.2800,
        },
    ).json()["id"]
    _pay_order(client, order_id, 120.0, "evt_track_1")

    # Another customer cannot subscribe to this order's SSE stream.
    forbidden = client.get(
        f"/api/orders/{order_id}/track?max_events=1",
        headers={"Authorization": f"Bearer {other_cust_token}"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"

    # Set up rider, move order to READY, dispatch, and accept.
    _, rider_token = _register_and_login(client, "trider@example.com", "RIDER")
    rider_id = client.post(
        "/api/riders",
        headers={"Authorization": f"Bearer {rider_token}"},
        json={"capacity": 2},
    ).json()["id"]
    client.post(
        f"/api/riders/{rider_id}/location",
        headers={"Authorization": f"Bearer {rider_token}"},
        json={"lat": 13.0830, "lng": 80.2710},
    )
    client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "READY"},
    )
    with session_factory() as db:
        run_dispatch_tick(db, fake_redis)
    offer_id = client.get(
        f"/api/riders/{rider_id}/offers",
        headers={"Authorization": f"Bearer {rider_token}"},
    ).json()["offers"][0]["offer_id"]
    client.post(
        f"/api/riders/{rider_id}/offers/{offer_id}/accept",
        headers={"Authorization": f"Bearer {rider_token}"},
    )

    # Stream 3 events: initial snapshot, location update (rider moved >25m), and PICKED_UP status.
    collected_lines: list[str] = []

    def trigger_updates() -> None:
        time.sleep(0.15)
        client.post(
            f"/api/riders/{rider_id}/location",
            headers={"Authorization": f"Bearer {rider_token}"},
            json={"lat": 13.0880, "lng": 80.2740},
        )
        time.sleep(0.15)
        client.post(
            f"/api/orders/{order_id}/status",
            headers={"Authorization": f"Bearer {rider_token}"},
            json={"status": "PICKED_UP"},
        )

    updater = threading.Thread(target=trigger_updates)
    updater.start()
    with client.stream(
        "GET",
        f"/api/orders/{order_id}/track?max_events=3",
        headers={"Authorization": f"Bearer {cust_token}"},
    ) as stream_res:
        assert stream_res.status_code == 200
        for line in stream_res.iter_lines():
            if line:
                collected_lines.append(line)
    updater.join(timeout=3)

    events = _parse_sse_events(collected_lines)
    assert len(events) == 3
    assert events[0][0] == "snapshot"
    assert events[0][1]["eta"]["is_estimate"] is True
    assert events[0][1]["eta"]["eta_minutes"] >= 1
    assert events[1][0] == "location_update"
    assert events[1][1]["rider_location"]["lat"] == 13.0880
    assert events[2][0] == "status_update"
    assert events[2][1]["status"] == "PICKED_UP"


def test_ai_support_grounded_answers_missing_data_and_ownership(
    client: TestClient,
    session_factory: sessionmaker[Session],
    fake_redis: FakeRedis,
) -> None:
    _, rest_token = _register_and_login(client, "srest@example.com", "RESTAURANT")
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Support Bistro", "lat": 13.0827, "lng": 80.2707},
    ).json()["id"]
    _, cust_token = _register_and_login(client, "scust@example.com", "CUSTOMER")
    _, other_token = _register_and_login(client, "sother@example.com", "CUSTOMER")

    order_id = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": rest_id,
            "items": [{"name": "Idli", "quantity": 2, "unit_price": 50}],
            "delivery_lat": 13.0950,
            "delivery_lng": 80.2750,
        },
    ).json()["id"]
    _pay_order(client, order_id, 100.0, "evt_sup_1")

    # Missing order -> 404.
    missing = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "order_id": str(uuid.uuid4()),
            "question": "Where is my order?",
        },
    )
    assert missing.status_code == 404

    # Other customer -> 403.
    forbidden = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {other_token}"},
        json={"order_id": order_id, "question": "Where is my order?"},
    )
    assert forbidden.status_code == 403

    # Unavailable rider location and ETA -> safe grounded response, no invented values.
    unassigned = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"order_id": order_id, "question": "Where is my order?"},
    )
    assert unassigned.status_code == 200
    u_body = unassigned.json()
    assert u_body["tools_used"] == [
        "get_order_status",
        "get_rider_location",
        "calculate_order_eta",
        "classify_delay_reason",
    ]
    assert u_body["data"]["order_status"]["status"] == "PLACED"
    assert u_body["data"]["rider_location"]["available"] is False
    assert u_body["data"]["eta"]["eta_minutes"] is None
    assert "not currently available" in u_body["answer"]

    # Restaurant accepts 20 minutes ago -> delay classified as RESTAURANT_PREP_DELAY.
    client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    with session_factory() as db:
        order = db.get(Order, uuid.UUID(order_id))
        assert order is not None
        order.accepted_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        db.commit()

    late_res = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"order_id": order_id, "question": "Why is my order late?"},
    )
    assert late_res.status_code == 200
    assert late_res.json()["data"]["delay_reason"]["delay_code"] == "RESTAURANT_PREP_DELAY"

    # AI support refuses to mutate order or rider assignments.
    mutate_res = client.post(
        "/api/support/ask",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"order_id": order_id, "question": "Please cancel my order right now"},
    )
    assert mutate_res.status_code == 200
    assert mutate_res.json()["tools_used"] == []
    assert "cannot modify" in mutate_res.json()["answer"].lower()
