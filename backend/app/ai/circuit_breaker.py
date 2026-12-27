import time
from enum import Enum
from threading import Lock


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """Minimal per-provider circuit breaker.

    Opens after ``failure_threshold`` consecutive failures and stays open for
    ``reset_timeout_seconds``, after which it allows exactly one trial
    request (half-open): success closes it, failure re-opens it for another
    cooldown. Mirrors the role Resilience4j's CircuitBreaker plays in the
    Java gateway, without the extra dependency.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        reset_timeout_seconds: float = 30.0,
        trial_timeout_seconds: float | None = None,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._reset_timeout_seconds = reset_timeout_seconds
        # Must outlast the longest call, or a second trial starts beside the first.
        self._trial_timeout_seconds = trial_timeout_seconds or reset_timeout_seconds
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._trial_started_at: float | None = None
        self._lock = Lock()

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_half_open()
            return self._state

    def allow_request(self) -> bool:
        with self._lock:
            self._maybe_half_open()
            if self._state != CircuitState.HALF_OPEN:
                return self._state == CircuitState.CLOSED
            now = time.monotonic()
            # A trial that never reported back expires, so it cannot wedge the breaker.
            if (
                self._trial_started_at is not None
                and now - self._trial_started_at < self._trial_timeout_seconds
            ):
                return False
            self._trial_started_at = now
            return True

    def release_trial(self) -> None:
        """Give back a trial slot when the call was abandoned (e.g. client disconnect)."""
        with self._lock:
            self._trial_started_at = None

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._state = CircuitState.CLOSED
            self._opened_at = None
            self._trial_started_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            self._trial_started_at = None
            if (
                self._state == CircuitState.HALF_OPEN
                or self._consecutive_failures >= self._failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = time.monotonic()

    def _maybe_half_open(self) -> None:
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            if time.monotonic() - self._opened_at >= self._reset_timeout_seconds:
                self._state = CircuitState.HALF_OPEN
