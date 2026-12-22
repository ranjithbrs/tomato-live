from fastapi.testclient import TestClient

from app.api import health as health_api
from app.main import app

client = TestClient(app)


def test_health_ok(monkeypatch) -> None:
    monkeypatch.setattr(health_api, "check_database_connection", lambda: True)
    monkeypatch.setattr(health_api, "check_redis_connection", lambda: True)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "up",
        "redis": "up",
    }


def test_health_degraded_when_dependency_down(monkeypatch) -> None:
    monkeypatch.setattr(health_api, "check_database_connection", lambda: True)
    monkeypatch.setattr(health_api, "check_redis_connection", lambda: False)

    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "database": "up",
        "redis": "down",
    }


def test_swagger_docs_available() -> None:
    response = client.get("/docs")

    assert response.status_code == 200
