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


@pytest.fixture(autouse=True)
def _reset_limits() -> None:
    from app.core.dependencies import get_abuse_guard
    from app.middleware.rate_limit import limiter

    get_abuse_guard.cache_clear()
    limiter.reset()
