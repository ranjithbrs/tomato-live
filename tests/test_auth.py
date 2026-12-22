import os
from collections.abc import Generator

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.database import Base, get_db
from app.core.dependencies import require_roles
from app.core.security import create_access_token
from app.main import create_app
from app.models.user import User, UserRole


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
def auth_client(db_session: Session) -> Generator[TestClient, None, None]:
    test_app = create_app()

    @test_app.get("/api/test/restaurant-only")
    def restaurant_only(
        user: User = Depends(require_roles(UserRole.RESTAURANT)),
    ) -> dict[str, str]:
        return {"user_id": str(user.id), "role": user.role.value}

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    test_app.dependency_overrides[get_db] = override_get_db
    with TestClient(test_app) as client:
        yield client


def test_register_and_login_success(auth_client: TestClient) -> None:
    register_res = auth_client.post(
        "/api/auth/register",
        json={
            "email": "Ranjith.Customer@Example.com",
            "full_name": "Ranjith Customer",
            "password": "StrongPassword123",
            "role": "customer",
        },
    )
    assert register_res.status_code == 201
    created = register_res.json()
    assert created["email"] == "ranjith.customer@example.com"
    assert created["role"] == "CUSTOMER"
    assert "password_hash" not in created

    login_res = auth_client.post(
        "/api/auth/login",
        json={
            "email": "ranjith.customer@example.com",
            "password": "StrongPassword123",
        },
    )
    assert login_res.status_code == 200
    body = login_res.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["user"]["role"] == "CUSTOMER"
    assert "password_hash" not in body["user"]

    me_res = auth_client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "ranjith.customer@example.com"


def test_duplicate_email_returns_conflict(auth_client: TestClient) -> None:
    payload = {
        "email": "dup@example.com",
        "full_name": "First User",
        "password": "StrongPassword123",
        "role": "CUSTOMER",
    }
    first = auth_client.post("/api/auth/register", json=payload)
    assert first.status_code == 201

    second = auth_client.post("/api/auth/register", json=payload)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"


def test_admin_self_registration_rejected(auth_client: TestClient) -> None:
    res = auth_client.post(
        "/api/auth/register",
        json={
            "email": "admin@example.com",
            "full_name": "Admin User",
            "password": "StrongPassword123",
            "role": "ADMIN",
        },
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ROLE_NOT_ALLOWED"


def test_invalid_login_returns_standard_error(auth_client: TestClient) -> None:
    auth_client.post(
        "/api/auth/register",
        json={
            "email": "user@example.com",
            "full_name": "Valid User",
            "password": "StrongPassword123",
            "role": "RIDER",
        },
    )

    wrong_pw = auth_client.post(
        "/api/auth/login",
        json={"email": "user@example.com", "password": "WrongPassword"},
    )
    assert wrong_pw.status_code == 401
    assert wrong_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

    unknown_email = auth_client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "StrongPassword123"},
    )
    assert unknown_email.status_code == 401
    assert unknown_email.json()["error"]["code"] == "INVALID_CREDENTIALS"


def test_missing_and_invalid_tokens(auth_client: TestClient) -> None:
    missing = auth_client.get("/api/auth/me")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"

    invalid = auth_client.get(
        "/api/auth/me",
        headers={"Authorization": "Bearer not.a.valid.jwt"},
    )
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "INVALID_TOKEN"


def test_expired_token_rejected(auth_client: TestClient) -> None:
    expired = create_access_token(
        subject="00000000-0000-0000-0000-000000000001",
        role="CUSTOMER",
        expires_minutes=-1,
    )
    res = auth_client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_role_based_access_control(auth_client: TestClient) -> None:
    customer_res = auth_client.post(
        "/api/auth/register",
        json={
            "email": "cust@example.com",
            "full_name": "Cust One",
            "password": "StrongPassword123",
            "role": "CUSTOMER",
        },
    )
    assert customer_res.status_code == 201
    customer_login = auth_client.post(
        "/api/auth/login",
        json={"email": "cust@example.com", "password": "StrongPassword123"},
    )
    customer_token = customer_login.json()["access_token"]

    forbidden = auth_client.get(
        "/api/test/restaurant-only",
        headers={"Authorization": f"Bearer {customer_token}"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"

    rest_res = auth_client.post(
        "/api/auth/register",
        json={
            "email": "rest@example.com",
            "full_name": "Rest One",
            "password": "StrongPassword123",
            "role": "RESTAURANT",
        },
    )
    assert rest_res.status_code == 201
    rest_login = auth_client.post(
        "/api/auth/login",
        json={"email": "rest@example.com", "password": "StrongPassword123"},
    )
    rest_token = rest_login.json()["access_token"]

    allowed = auth_client.get(
        "/api/test/restaurant-only",
        headers={"Authorization": f"Bearer {rest_token}"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["role"] == "RESTAURANT"


def test_validation_error_uses_standard_envelope(auth_client: TestClient) -> None:
    res = auth_client.post(
        "/api/auth/register",
        json={
            "email": "not-an-email",
            "full_name": "A",
            "password": "short",
            "role": "UNKNOWN",
        },
    )
    assert res.status_code == 422
    body = res.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert isinstance(body["error"]["details"], list)
    assert len(body["error"]["details"]) >= 1
