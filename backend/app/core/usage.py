"""Global daily budgets, behind one interface.

``MemoryUsageStore`` resets whenever the process restarts.
``DatabaseUsageStore`` keeps the counters in PostgreSQL (Neon free tier), so a
restart or a sleeping free instance cannot refill the day's budget. It fails
closed: if the counter cannot be read and written, the request is refused.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import lru_cache
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.logging import get_logger
from app.core.quota import DailyBudget

log = get_logger(__name__)

# There are no accounts yet; the column exists from the first version of the table.
ANONYMOUS_TENANT = "anonymous"

_CREATE_TABLE = text(
    "CREATE TABLE IF NOT EXISTS ai_usage_daily ("
    " tenant_id TEXT NOT NULL, day DATE NOT NULL, scope TEXT NOT NULL,"
    " used INTEGER NOT NULL, PRIMARY KEY (tenant_id, day, scope))"
)
# One atomic statement: no row comes back once the limit is reached.
_TAKE = text(
    "INSERT INTO ai_usage_daily AS u (tenant_id, day, scope, used)"
    " VALUES (:tenant, :day, :scope, 1)"
    " ON CONFLICT (tenant_id, day, scope) DO UPDATE SET used = u.used + 1"
    " WHERE u.used < :limit"
    " RETURNING used"
)


class UsageStoreError(Exception):
    """The budget could not be verified, so nothing may be spent."""


class UsageStore(Protocol):
    async def take(self, scope: str, limit: int) -> bool:
        """Count one unit of ``scope`` for today, or return False at the limit."""


class MemoryUsageStore:
    def __init__(self) -> None:
        self._budgets: dict[tuple[str, int], DailyBudget] = {}

    async def take(self, scope: str, limit: int) -> bool:
        budget = self._budgets.setdefault((scope, limit), DailyBudget(limit))
        return budget.take()


class DatabaseUsageStore:
    def __init__(
        self,
        engine: Callable[[], AsyncEngine] = get_engine,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        timeout_seconds: float = 5.0,
    ) -> None:
        self._engine = engine
        self._today = today
        self._timeout = timeout_seconds
        self._table_ready = False

    async def take(self, scope: str, limit: int) -> bool:
        if limit <= 0:
            return False
        try:
            async with asyncio.timeout(self._timeout):
                return await self._take(scope, limit)
        except Exception as exc:  # noqa: BLE001 - every storage failure fails closed
            # The type only: connection errors can carry the database address.
            log.error("usage_store_unavailable", error_type=type(exc).__name__)
            raise UsageStoreError("usage store unavailable") from exc

    async def _take(self, scope: str, limit: int) -> bool:
        engine = self._engine()
        if not self._table_ready:
            async with engine.begin() as conn:
                await conn.execute(_CREATE_TABLE)
            self._table_ready = True
        params = {"tenant": ANONYMOUS_TENANT, "day": self._today(), "scope": scope, "limit": limit}
        async with engine.begin() as conn:
            row = (await conn.execute(_TAKE, params)).first()
        return row is not None


@lru_cache
def get_usage_store() -> UsageStore:
    return DatabaseUsageStore() if get_settings().quota_store == "database" else MemoryUsageStore()
