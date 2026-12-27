"""Daily budgets (global, per address, per session), behind one interface.

``MemoryUsageStore`` resets whenever the process restarts and is for
development. ``DatabaseUsageStore`` keeps the counters in PostgreSQL, so they
survive restarts and are shared by every instance. It fails closed: if the
counters cannot be read and written, the request is refused.
"""

import asyncio
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.logging import get_logger

log = get_logger(__name__)

# There are no accounts yet; the column exists from the first version of the table.
ANONYMOUS_TENANT = "anonymous"

# Counters older than this are deleted.
RETENTION_DAYS = 7
_SWEEP_INTERVAL_SECONDS = 3600.0

# Concurrent CREATE TABLE IF NOT EXISTS can still collide, so instances queue.
_SCHEMA_LOCK = text("SELECT pg_advisory_xact_lock(hashtext('ai_usage_daily'))")
_CREATE_TABLE = text(
    "CREATE TABLE IF NOT EXISTS ai_usage_daily ("
    " tenant_id TEXT NOT NULL, day DATE NOT NULL, scope TEXT NOT NULL,"
    " used INTEGER NOT NULL, PRIMARY KEY (tenant_id, day, scope))"
)
_CREATE_INDEX = text("CREATE INDEX IF NOT EXISTS ai_usage_daily_day ON ai_usage_daily (day)")
# The day is the database's UTC date, so instances with skewed clocks agree.
_DAY = "COALESCE(CAST(:day AS DATE), (now() AT TIME ZONE 'utc')::date)"
# One atomic statement: no row comes back once the limit is reached.
_TAKE = text(
    "INSERT INTO ai_usage_daily AS u (tenant_id, day, scope, used)"
    f" VALUES (:tenant, {_DAY}, :scope, 1)"
    " ON CONFLICT (tenant_id, day, scope) DO UPDATE SET used = u.used + 1"
    " WHERE u.used < :limit"
    " RETURNING used"
)
_SWEEP = text(f"DELETE FROM ai_usage_daily WHERE day < {_DAY} - CAST(:keep AS INTEGER)")


class UsageStoreError(Exception):
    """The budget could not be verified, so nothing may be spent."""


class _Exhausted(Exception):
    """Raised inside a transaction so that every earlier increment rolls back."""

    def __init__(self, scope: str) -> None:
        self.scope = scope


class UsageStore(Protocol):
    async def take(self, scope: str, limit: int) -> bool:
        """Count one unit of ``scope`` for today, or return False at the limit."""

    async def take_all(self, counters: Sequence[tuple[str, int]]) -> str | None:
        """Count one unit of every ``(scope, limit)``, or of none.

        Returns the first scope that is at its limit. Callers must list shared
        scopes last and keep one order, which rules out deadlocks.
        """


class MemoryUsageStore:
    def __init__(self, today: Callable[[], date] = lambda: datetime.now(UTC).date()) -> None:
        self._today = today
        self._day = today()
        self._used: dict[str, int] = {}

    async def take(self, scope: str, limit: int) -> bool:
        return await self.take_all([(scope, limit)]) is None

    async def take_all(self, counters: Sequence[tuple[str, int]]) -> str | None:
        # No await below, so this is atomic on the event loop.
        if self._today() != self._day:
            self._day = self._today()
            self._used.clear()
        for scope, limit in counters:
            if self._used.get(scope, 0) >= limit:
                return scope
        for scope, _ in counters:
            self._used[scope] = self._used.get(scope, 0) + 1
        return None


class DatabaseUsageStore:
    def __init__(
        self,
        engine: Callable[[], AsyncEngine] = get_engine,
        today: Callable[[], date] | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._engine = engine
        self._today = today
        self._timeout = timeout_seconds
        self._table_ready = False
        self._swept_at: float | None = None

    async def take(self, scope: str, limit: int) -> bool:
        return await self.take_all([(scope, limit)]) is None

    async def take_all(self, counters: Sequence[tuple[str, int]]) -> str | None:
        try:
            async with asyncio.timeout(self._timeout):
                await self._prepare()
                return await self._take_all(counters)
        except Exception as exc:  # noqa: BLE001 - every storage failure fails closed
            # The type only: connection errors can carry the database address.
            log.error("usage_store_unavailable", error_type=type(exc).__name__)
            raise UsageStoreError("usage store unavailable") from exc

    def _day(self) -> date | None:
        return self._today() if self._today else None

    async def _prepare(self) -> None:
        engine = self._engine()
        if not self._table_ready:
            async with engine.begin() as conn:
                await conn.execute(_SCHEMA_LOCK)
                await conn.execute(_CREATE_TABLE)
                await conn.execute(_CREATE_INDEX)
            self._table_ready = True
        now = time.monotonic()
        if self._swept_at is None or now - self._swept_at >= _SWEEP_INTERVAL_SECONDS:
            async with engine.begin() as conn:
                await conn.execute(_SWEEP, {"day": self._day(), "keep": RETENTION_DAYS})
            self._swept_at = now

    async def _take_all(self, counters: Sequence[tuple[str, int]]) -> str | None:
        day = self._day()
        try:
            async with self._engine().begin() as conn:
                for scope, limit in counters:
                    params = {"tenant": ANONYMOUS_TENANT, "day": day, "scope": scope}
                    if limit <= 0:
                        raise _Exhausted(scope)
                    if (await conn.execute(_TAKE, {**params, "limit": limit})).first() is None:
                        raise _Exhausted(scope)
        except _Exhausted as exhausted:
            return exhausted.scope
        return None


@lru_cache
def get_usage_store() -> UsageStore:
    return DatabaseUsageStore() if get_settings().quota_store == "database" else MemoryUsageStore()
