import hashlib
import hmac
import json
import os
import time
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.config import get_settings
from app.core.database import Base, get_db
from app.main import create_app
from app.models.payment import Payment

TEST_WEBHOOK_SECRET = "whsec_aiopen_r2_test"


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
def client(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", TEST_WEBHOOK_SECRET)
    get_settings.cache_clear()

    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    test_app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(test_app) as test_client:
            yield test_client
    finally:
        get_settings.cache_clear()


def _sign_payload(
    raw_body: bytes,
    secret: str = TEST_WEBHOOK_SECRET,
    timestamp: int | None = None,
) -> str:
    ts = timestamp if timestamp is not None else int(time.time())
    signed_message = f"{ts}.".encode("utf-8") + raw_body
    digest = hmac.new(
        secret.encode("utf-8"),
        signed_message,
        hashlib.sha256,
    ).hexdigest()
    return f"t={ts},v1={digest}"


def _setup_pending_order(client: TestClient) -> tuple[dict[str, str], str]:
    client.post(
        "/api/auth/register",
        json={
            "email": "payrest@example.com",
            "full_name": "Pay Restaurant",
            "password": "StrongPassword123",
            "role": "RESTAURANT",
        },
    )
    rest_token = client.post(
        "/api/auth/login",
        json={"email": "payrest@example.com", "password": "StrongPassword123"},
    ).json()["access_token"]
    rest_id = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"name": "Pay Kitchen", "lat": 13.08, "lng": 80.27},
    ).json()["id"]

    client.post(
        "/api/auth/register",
        json={
            "email": "paycust@example.com",
            "full_name": "Pay Customer",
            "password": "StrongPassword123",
            "role": "CUSTOMER",
        },
    )
    cust_token = client.post(
        "/api/auth/login",
        json={"email": "paycust@example.com", "password": "StrongPassword123"},
    ).json()["access_token"]

    order = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": rest_id,
            "items": [{"name": "Pasta", "quantity": 2, "unit_price": 125}],
        },
    ).json()
    return {"customer": cust_token, "restaurant": rest_token}, order["id"]


def test_valid_webhook_marks_order_placed_and_handles_duplicate_retry(
    client: TestClient, db_session: Session
) -> None:
    tokens, order_id = _setup_pending_order(client)

    raw_body = json.dumps(
        {
            "id": "evt_pay_001",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 250.0},
        }
    ).encode("utf-8")
    sig = _sign_payload(raw_body)

    first = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "processed"
    assert first.json()["order_status"] == "PLACED"

    # Restaurant can now accept the paid order.
    accepted = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {tokens['restaurant']}"},
        json={"status": "ACCEPTED"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"

    # Duplicate webhook delivery with same event ID must be idempotent.
    replay = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "already_processed"
    assert len(db_session.scalars(select(Payment)).all()) == 1


def test_invalid_and_tampered_webhook_signatures_rejected(
    client: TestClient,
) -> None:
    tokens, order_id = _setup_pending_order(client)

    raw_body = json.dumps(
        {
            "id": "evt_bad_sig",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 250},
        }
    ).encode("utf-8")

    missing = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "MISSING_WEBHOOK_SIGNATURE"

    wrong_secret_sig = _sign_payload(raw_body, secret="wrong_secret")
    invalid = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": wrong_secret_sig,
        },
    )
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "INVALID_WEBHOOK_SIGNATURE"

    # Signature valid for raw_body, but wire payload is tampered.
    valid_sig = _sign_payload(raw_body)
    tampered_body = json.dumps(
        {
            "id": "evt_bad_sig",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 1},
        }
    ).encode("utf-8")
    tampered = client.post(
        "/api/payments/webhook",
        content=tampered_body,
        headers={"Content-Type": "application/json", "X-Signature": valid_sig},
    )
    assert tampered.status_code == 401

    order = client.get(
        f"/api/orders/{order_id}",
        headers={"Authorization": f"Bearer {tokens['customer']}"},
    ).json()
    assert order["status"] == "PENDING_PAYMENT"


def test_expired_webhook_timestamp_rejected(client: TestClient) -> None:
    _, order_id = _setup_pending_order(client)

    raw_body = json.dumps(
        {
            "id": "evt_expired",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 250},
        }
    ).encode("utf-8")
    old_ts = int(time.time()) - 600
    sig = _sign_payload(raw_body, timestamp=old_ts)

    res = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "EXPIRED_WEBHOOK_TIMESTAMP"


def test_incorrect_payment_amount_rejected(client: TestClient) -> None:
    tokens, order_id = _setup_pending_order(client)

    raw_body = json.dumps(
        {
            "id": "evt_wrong_amount",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 100.0},
        }
    ).encode("utf-8")
    sig = _sign_payload(raw_body)

    res = client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "PAYMENT_AMOUNT_MISMATCH"

    order = client.get(
        f"/api/orders/{order_id}",
        headers={"Authorization": f"Bearer {tokens['customer']}"},
    ).json()
    assert order["status"] == "PENDING_PAYMENT"
