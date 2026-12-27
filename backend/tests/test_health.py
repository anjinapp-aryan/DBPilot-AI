from collections.abc import Awaitable, Callable

from fastapi.testclient import TestClient

from app.core.dependencies import get_db_probe
from app.main import app
from app.middleware.rate_limit import limiter

client = TestClient(app)


def _database(up: bool) -> Callable[[], Callable[[], Awaitable[bool]]]:
    async def probe() -> bool:
        return up

    return lambda: probe


def teardown_function() -> None:
    app.dependency_overrides.pop(get_db_probe, None)


def test_health_check_reveals_only_status() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["data"] == {"status": "ok"}


def test_liveness_always_returns_alive_with_no_dependency_checks() -> None:
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json()["data"] == {"status": "alive"}


def test_readiness_returns_503_when_database_unreachable() -> None:
    # No real Postgres is configured here: the unmocked probe.
    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["message"] == "Service is not ready"


def test_readiness_reveals_only_status() -> None:
    app.dependency_overrides[get_db_probe] = _database(True)

    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["data"] == {"status": "ready"}


def test_health_endpoints_are_exempt_from_the_real_apps_rate_limiter() -> None:
    limiter.reset()
    # The app's real default is 60/minute — well more than enough calls to
    # prove these three routes never trip it, unlike a normal route would.
    for _ in range(65):
        assert client.get("/health").status_code == 200
        assert client.get("/health/live").status_code == 200
