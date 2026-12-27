"""Hermetic configuration for the whole suite.

Settings normally reads ``.env`` from the working directory and the process
environment. Both are neutralised here, before any app module is imported, so
results never depend on a developer's local credentials.
"""

import os

import pytest

from app.core.config import Settings

Settings.model_config["env_file"] = None
_names = {name.upper() for name in Settings.model_fields} | {
    "DEEP_SHEEK_NVIDIA_API_KEY",
    "RENDER_EXTERNAL_HOSTNAME",
}
for _key in [k for k in os.environ if k.upper() in _names]:
    del os.environ[_key]
os.environ["ALLOWED_HOSTS"] = "testserver"


# CI sets REQUIRE_DATABASE_TESTS: there, a skipped test means a gate did not run.
_REQUIRE_ALL = bool(os.environ.get("REQUIRE_DATABASE_TESTS"))
_skipped: list[str] = []


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.skipped:
        _skipped.append(report.nodeid)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if _REQUIRE_ALL and _skipped:
        print(f"\nREQUIRE_DATABASE_TESTS is set but tests were skipped: {_skipped}")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        if _REQUIRE_ALL:
            pytest.fail("REQUIRE_DATABASE_TESTS is set but TEST_DATABASE_URL is not")
        pytest.skip("needs a PostgreSQL server (TEST_DATABASE_URL)")
    return url


@pytest.fixture(autouse=True)
def _reset_limits() -> None:
    from app.core.dependencies import get_abuse_guard, get_readiness_probe
    from app.middleware.rate_limit import limiter

    get_abuse_guard.cache_clear()
    get_readiness_probe.cache_clear()
    limiter.reset()
