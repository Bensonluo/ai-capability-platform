"""Daily quota counter (L3): Redis INCRBYFLOAT, injectable.

Key: cap:l3:{YYYY-MM-DD}:ws{workspace_id}:{dimension}, TTL 48h.
Workspace-level; per-key attribution requires the consumer header.
"""

from __future__ import annotations

import datetime as _dt
import logging
from typing import Protocol

log = logging.getLogger(__name__)

TTL_SECONDS = 48 * 3600


def day_key(ts: _dt.datetime) -> str:
    """Event timestamp -> counting day (UTC-truncated)."""
    return ts.astimezone(_dt.UTC).strftime("%Y-%m-%d")


class DayCounter(Protocol):
    async def incr_day(self, day: str, workspace_id: int, dimension: str, quantity: float) -> float:
        """Add and return the new total for (day, workspace, dimension)."""
        ...


class RedisDayCounter:
    """Production: redis.asyncio with lazy connect; caller handles failures."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._redis = None

    async def _client(self):
        if self._redis is None:
            from redis import asyncio as aioredis

            self._redis = aioredis.from_url(self._url, decode_responses=True)
        return self._redis

    async def incr_day(self, day: str, workspace_id: int, dimension: str, quantity: float) -> float:
        key = f"cap:l3:{day}:ws{workspace_id}:{dimension}"
        r = await self._client()
        pipe = r.pipeline()
        pipe.incrbyfloat(key, quantity)
        pipe.expire(key, TTL_SECONDS)
        new, _ = await pipe.execute()
        return float(new)


class InMemoryDayCounter:
    """In-process counter for tests (lost on restart)."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, int, str], float] = {}

    async def incr_day(self, day: str, workspace_id: int, dimension: str, quantity: float) -> float:
        k = (day, workspace_id, dimension)
        self.counts[k] = self.counts.get(k, 0.0) + quantity
        return self.counts[k]


def build_counter(url: str) -> DayCounter:
    """Build a counter from a redis URL; "memory://" -> in-process."""
    if url.startswith("memory://"):
        return InMemoryDayCounter()
    return RedisDayCounter(url)


# ---- Monthly counter (L4 real-time budget gate) ----
# Same pattern as DayCounter, month granularity: usage events INCR the
# tenant's month total in near real time; task submit checks it before
# accepting new work (soft-stop: over-budget tenants cannot START new tasks).

MONTH_TTL_SECONDS = 40 * 24 * 3600


def month_key(ts: _dt.datetime) -> str:
    """Event timestamp -> counting month (UTC)."""
    return ts.astimezone(_dt.UTC).strftime("%Y-%m")


class MonthCounter(Protocol):
    async def incr_month(self, month: str, tenant_id: int, quantity: float) -> float:
        """Add and return the new total for (month, tenant)."""
        ...

    async def get_month(self, month: str, tenant_id: int) -> float:
        """Current month total (0 when unset)."""
        ...


class RedisMonthCounter:
    """Production: redis.asyncio with lazy connect; caller handles failures."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._redis = None

    async def _client(self):
        if self._redis is None:
            from redis import asyncio as aioredis

            self._redis = aioredis.from_url(self._url, decode_responses=True)
        return self._redis

    async def incr_month(self, month: str, tenant_id: int, quantity: float) -> float:
        key = f"cap:l4:{month}:tenant{tenant_id}"
        r = await self._client()
        pipe = r.pipeline()
        pipe.incrbyfloat(key, quantity)
        pipe.expire(key, MONTH_TTL_SECONDS)
        new, _ = await pipe.execute()
        return float(new)

    async def get_month(self, month: str, tenant_id: int) -> float:
        key = f"cap:l4:{month}:tenant{tenant_id}"
        r = await self._client()
        val = await r.get(key)
        return float(val or 0.0)


class InMemoryMonthCounter:
    """In-process counter for tests (lost on restart)."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, int], float] = {}

    async def incr_month(self, month: str, tenant_id: int, quantity: float) -> float:
        k = (month, tenant_id)
        self.counts[k] = self.counts.get(k, 0.0) + quantity
        return self.counts[k]

    async def get_month(self, month: str, tenant_id: int) -> float:
        return self.counts.get((month, tenant_id), 0.0)


def build_month_counter(url: str) -> MonthCounter:
    """Build a month counter from a redis URL; "memory://" -> in-process."""
    if url.startswith("memory://"):
        return InMemoryMonthCounter()
    return RedisMonthCounter(url)
