"""Request limits and daily budget for the anonymous AI endpoints.

State lives in process memory: it resets when the process restarts (including a
free-tier host waking from sleep) and is not shared between workers. The
providers' own free-tier quotas remain the hard ceiling.
"""

import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Lock

from app.core.config import Settings
from app.core.exceptions import RateLimitException

_SECONDS_PER_MINUTE = 60.0


class DailyBudget:
    """A counter that refills at UTC midnight."""

    def __init__(
        self, limit: int, today: Callable[[], str] = lambda: datetime.now(UTC).date().isoformat()
    ) -> None:
        self._limit = limit
        self._today = today
        self._lock = Lock()
        self._day = today()
        self._used = 0

    def take(self) -> bool:
        with self._lock:
            if self._today() != self._day:
                self._day, self._used = self._today(), 0
            if self._used >= self._limit:
                return False
            self._used += 1
            return True


class AbuseGuard:
    def __init__(
        self,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], str] = lambda: datetime.now(UTC).date().isoformat(),
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._today = today
        self._lock = Lock()
        self._day = today()
        self._total = 0
        self._active = 0
        self._ip_day: dict[str, int] = {}
        self._session_day: dict[str, int] = {}
        self._ip_recent: dict[str, deque[float]] = {}

    def acquire(self, ip: str, session: str | None) -> None:
        """Count one request, or raise RateLimitException. Pair with release()."""
        limits = self._settings
        with self._lock:
            self._roll_day()
            if self._total >= limits.ai_daily_request_budget:
                self._reject("daily_budget", "The demo's daily AI budget is used up.")
            if self._ip_day.get(ip, 0) >= limits.ai_ip_requests_per_day:
                self._reject("ip_day", "You reached today's request limit.")
            if session and self._session_day.get(session, 0) >= limits.ai_session_requests_per_day:
                self._reject("session_day", "This session reached today's request limit.")

            now = self._clock()
            recent = self._ip_recent.get(ip, deque())
            while recent and now - recent[0] >= _SECONDS_PER_MINUTE:
                recent.popleft()
            if len(recent) >= limits.ai_ip_requests_per_minute:
                self._reject("ip_minute", "Too many requests. Wait a minute and try again.")
            if self._active >= limits.ai_max_concurrent_requests:
                self._reject("concurrency", "The demo is busy. Please try again shortly.")

            recent.append(now)
            self._ip_recent[ip] = recent  # stored only for accepted requests
            self._total += 1
            self._active += 1
            self._ip_day[ip] = self._ip_day.get(ip, 0) + 1
            if session:
                self._session_day[session] = self._session_day.get(session, 0) + 1

    def release(self) -> None:
        with self._lock:
            self._active = max(0, self._active - 1)

    def _roll_day(self) -> None:
        # Clearing daily also bounds memory: at most one entry per counted request.
        day = self._today()
        if day != self._day:
            self._day = day
            self._total = 0
            self._ip_day.clear()
            self._session_day.clear()
            self._ip_recent.clear()

    @staticmethod
    def _reject(scope: str, message: str) -> None:
        raise RateLimitException(message, details=[{"scope": scope}])
