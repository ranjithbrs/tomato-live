import os
import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.database import Base, get_db
from app.main import create_app
from app.models.order import Order, OrderStatus, PaymentStatus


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
def client(db_session: Session) -> Generator[TestClient, None, None]:
    test_app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    test_app.dependency_overrides[get_db] = override_get_db
    with TestClient(test_app) as test_client:
        yield test_client


def _register_and_login(
    client: TestClient,
    email: str,
    role: str,
    full_name: str = "Test User",
) -> tuple[str, str]:
    reg = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "full_name": full_name,
            "password": "StrongPassword123",
            "role": role,
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["id"]

    login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "StrongPassword123"},
    )
    assert login.status_code == 200
    return user_id, login.json()["access_token"]


def _create_restaurant(client: TestClient, token: str, name: str = "Spice Hub") -> str:
    res = client.post(
        "/api/restaurants",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": name,
            "address": "Anna Nagar, Chennai",
            "lat": 13.085,
            "lng": 80.210,
        },
    )
    assert res.status_code == 201
    return res.json()["id"]


def test_create_order_computes_total_and_is_idempotent(
    client: TestClient, db_session: Session
) -> None:
    _, rest_token = _register_and_login(client, "rest1@example.com", "RESTAURANT")
    restaurant_id = _create_restaurant(client, rest_token)
    _, cust_token = _register_and_login(client, "cust1@example.com", "CUSTOMER")

    payload = {
        "restaurant_id": restaurant_id,
        "items": [
            {"name": "Masala Dosa", "quantity": 2, "unit_price": 120.5},
            {"name": "Filter Coffee", "quantity": 1, "price": 45},
        ],
        "delivery_lat": 13.0827,
        "delivery_lng": 80.2707,
    }
    headers = {
        "Authorization": f"Bearer {cust_token}",
        "Idempotency-Key": "order-key-001",
    }

    first = client.post("/api/orders", json=payload, headers=headers)
    assert first.status_code == 201
    first_body = first.json()
    assert first_body["status"] == "PENDING_PAYMENT"
    assert first_body["payment_status"] == "PENDING"
    assert first_body["total"] == 286.0

    # Repeating the exact same request with the same Idempotency-Key returns the same order.
    second = client.post("/api/orders", json=payload, headers=headers)
    assert second.status_code == 201
    assert second.json()["id"] == first_body["id"]

    order_count = len(db_session.scalars(select(Order)).all())
    assert order_count == 1

    # Reusing the same Idempotency-Key with a different payload must be rejected.
    different_payload = {
        "restaurant_id": restaurant_id,
        "items": [{"name": "Idli", "quantity": 1, "unit_price": 60}],
    }
    conflict = client.post("/api/orders", json=different_payload, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_idempotency_key_is_scoped_per_customer(client: TestClient) -> None:
    _, rest_token = _register_and_login(client, "rest2@example.com", "RESTAURANT")
    restaurant_id = _create_restaurant(client, rest_token)
    _, cust1_token = _register_and_login(client, "c1@example.com", "CUSTOMER")
    _, cust2_token = _register_and_login(client, "c2@example.com", "CUSTOMER")

    payload = {
        "restaurant_id": restaurant_id,
        "items": [{"name": "Biryani", "quantity": 1, "unit_price": 220}],
    }

    res1 = client.post(
        "/api/orders",
        json=payload,
        headers={
            "Authorization": f"Bearer {cust1_token}",
            "Idempotency-Key": "shared-client-key",
        },
    )
    res2 = client.post(
        "/api/orders",
        json=payload,
        headers={
            "Authorization": f"Bearer {cust2_token}",
            "Idempotency-Key": "shared-client-key",
        },
    )
    assert res1.status_code == 201
    assert res2.status_code == 201
    assert res1.json()["id"] != res2.json()["id"]


def test_cannot_accept_order_before_payment_succeeds(client: TestClient) -> None:
    _, rest_token = _register_and_login(client, "rest3@example.com", "RESTAURANT")
    restaurant_id = _create_restaurant(client, rest_token)
    _, cust_token = _register_and_login(client, "cust3@example.com", "CUSTOMER")

    created = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Paneer Wrap", "quantity": 1, "unit_price": 180}],
        },
    )
    order_id = created.json()["id"]

    accept_unpaid = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    assert accept_unpaid.status_code == 409
    assert accept_unpaid.json()["error"]["code"] == "PAYMENT_REQUIRED"


def test_order_state_machine_and_role_permissions(
    client: TestClient, db_session: Session
) -> None:
    _, rest_token = _register_and_login(client, "rest4@example.com", "RESTAURANT")
    restaurant_id = _create_restaurant(client, rest_token)
    _, cust_token = _register_and_login(client, "cust4@example.com", "CUSTOMER")
    _, rider_token = _register_and_login(client, "rider4@example.com", "RIDER")
    rider_profile_res = client.post(
        "/api/riders",
        headers={"Authorization": f"Bearer {rider_token}"},
        json={"capacity": 2},
    )
    assert rider_profile_res.status_code == 201
    rider_profile_id = rider_profile_res.json()["id"]

    created = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Meals", "quantity": 1, "unit_price": 150}],
        },
    )
    order_id = created.json()["id"]

    # Simulate Phase 4 verified payment moving order to PLACED and Phase 6 rider assignment.
    order = db_session.get(Order, uuid.UUID(order_id))
    assert order is not None
    order.status = OrderStatus.PLACED
    order.payment_status = PaymentStatus.SUCCEEDED
    order.assigned_rider_id = uuid.UUID(rider_profile_id)
    db_session.commit()

    # Invalid skip: PLACED -> READY is illegal.
    skip = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "READY"},
    )
    assert skip.status_code == 409
    assert skip.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    # Legal chain: PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED.
    accepted = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "ACCEPTED"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"

    # Customer cannot cancel after restaurant accepted.
    late_cancel = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {cust_token}"},
        json={"status": "CANCELLED", "reason": "Changed mind"},
    )
    assert late_cancel.status_code == 409
    assert late_cancel.json()["error"]["code"] == "CANCELLATION_NOT_ALLOWED"

    ready = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "READY"},
    )
    assert ready.status_code == 200
    assert ready.json()["status"] == "READY"

    # Restaurant cannot mark PICKED_UP.
    wrong_actor = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rest_token}"},
        json={"status": "PICKED_UP"},
    )
    assert wrong_actor.status_code == 403
    assert wrong_actor.json()["error"]["code"] == "ROLE_TRANSITION_FORBIDDEN"

    picked_up = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rider_token}"},
        json={"status": "PICKED_UP"},
    )
    assert picked_up.status_code == 200
    assert picked_up.json()["status"] == "PICKED_UP"

    delivered = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {rider_token}"},
        json={"status": "DELIVERED"},
    )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "DELIVERED"


def test_order_ownership_and_customer_cancellation(client: TestClient) -> None:
    _, rest1_token = _register_and_login(client, "rest5@example.com", "RESTAURANT")
    _, rest2_token = _register_and_login(client, "rest6@example.com", "RESTAURANT")
    restaurant_id = _create_restaurant(client, rest1_token)

    _, cust1_token = _register_and_login(client, "cust5@example.com", "CUSTOMER")
    _, cust2_token = _register_and_login(client, "cust6@example.com", "CUSTOMER")
    _, rider_token = _register_and_login(client, "rider5@example.com", "RIDER")

    created = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust1_token}"},
        json={
            "restaurant_id": restaurant_id,
            "items": [{"name": "Tea", "quantity": 2, "unit_price": 30}],
        },
    )
    order_id = created.json()["id"]

    # Other customer, other restaurant, and unassigned rider are all blocked.
    for token in (cust2_token, rest2_token, rider_token):
        res = client.get(
            f"/api/orders/{order_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "FORBIDDEN"

    # Owning customer can view and cancel while PENDING_PAYMENT.
    own_get = client.get(
        f"/api/orders/{order_id}",
        headers={"Authorization": f"Bearer {cust1_token}"},
    )
    assert own_get.status_code == 200

    cancelled = client.post(
        f"/api/orders/{order_id}/status",
        headers={"Authorization": f"Bearer {cust1_token}"},
        json={"status": "CANCELLED", "reason": "Ordered by mistake"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["cancellation_reason"] == "Ordered by mistake"
