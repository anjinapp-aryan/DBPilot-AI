"""Cached, single-flight, time-bounded readiness.

/health/ready is public. However often it is called, the database is probed at
most once per cache period, by one caller, with a deadline.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

from app.core.logging import get_logger

log = get_logger(__name__)


class ReadinessProbe:
    def __init__(
        self,
        ttl_seconds: float,
        timeout_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._timeout = timeout_seconds
        self._clock = clock
        self._lock = asyncio.Lock()
        self._result = False
        self._expires: float | None = None

    def _fresh(self) -> bool:
        return self._expires is not None and self._clock() < self._expires

    async def check(self, probe: Callable[[], Awaitable[bool]]) -> bool:
        if not self._fresh():
            async with self._lock:
                # Whoever held the lock may have just refreshed it.
                if not self._fresh():
                    try:
                        async with asyncio.timeout(self._timeout):
                            self._result = await probe()
                    except Exception as exc:  # noqa: BLE001 - any failure means not ready
                        log.warning("readiness_probe_failed", error_type=type(exc).__name__)
                        self._result = False
                    self._expires = self._clock() + self._ttl
        return self._result
