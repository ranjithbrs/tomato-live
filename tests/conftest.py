import pytest

from app.core.config import get_settings


@pytest.fixture(autouse=True)
def _disable_embedded_worker_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests deterministic even when local .env enables the embedded worker."""
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKER", "false")
    get_settings.cache_clear()
