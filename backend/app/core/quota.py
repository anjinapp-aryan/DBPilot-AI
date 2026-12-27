"""Burst and concurrency limits for the anonymous AI endpoints.

These two live in process memory and apply per instance. Daily budgets
(global, per address, per session) are in app/core/usage.py.
"""

import time
from collections import deque
from collections.abc import Callable
from threading import Lock

from app.core.config import Settings
from app.core.exceptions import RateLimitException

_SECONDS_PER_MINUTE = 60.0
# Above this, addresses with nothing in the last minute are forgotten.
_MAX_TRACKED_ADDRESSES = 10_000


class AbuseGuard:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.monotonic) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = Lock()
        self._active = 0
        self._ip_active: dict[str, int] = {}
        self._ip_recent: dict[str, deque[float]] = {}

    def acquire(self, ip: str) -> None:
        """Admit one request, or raise RateLimitException. Pair with release()."""
        limits = self._settings
        with self._lock:
            now = self._clock()
            recent = self._ip_recent.get(ip, deque())
            while recent and now - recent[0] >= _SECONDS_PER_MINUTE:
                recent.popleft()
            if len(recent) >= limits.ai_ip_requests_per_minute:
                self._reject("ip_minute", "Too many requests. Wait a minute and try again.")
            # So that one slow or greedy address cannot hold every slot.
            if self._ip_active.get(ip, 0) >= limits.ai_ip_max_concurrent_requests:
                self._reject("ip_concurrency", "Wait for your earlier replies to finish.")
            if self._active >= limits.ai_max_concurrent_requests:
                self._reject("concurrency", "The demo is busy. Please try again shortly.")

            if len(self._ip_recent) >= _MAX_TRACKED_ADDRESSES:
                self._prune(now)
            recent.append(now)
            self._ip_recent[ip] = recent  # stored only for accepted requests
            self._active += 1
            self._ip_active[ip] = self._ip_active.get(ip, 0) + 1

    def release(self, ip: str) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)
            left = self._ip_active.get(ip, 0) - 1
            if left > 0:
                self._ip_active[ip] = left
            else:
                self._ip_active.pop(ip, None)

    def _prune(self, now: float) -> None:
        for ip, recent in list(self._ip_recent.items()):
            if not recent or now - recent[-1] >= _SECONDS_PER_MINUTE:
                del self._ip_recent[ip]

    @staticmethod
    def _reject(scope: str, message: str) -> None:
        raise RateLimitException(message, details=[{"scope": scope}])
