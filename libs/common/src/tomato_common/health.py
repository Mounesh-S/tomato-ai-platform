import asyncio
from collections.abc import Sequence
from typing import Protocol

import asyncpg
import redis.asyncio as aioredis

CHECK_TIMEOUT_S = 2.0


class HealthCheck(Protocol):
    name: str

    async def check(self) -> bool: ...


class PostgresCheck:
    name = "postgres"

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def check(self) -> bool:
        try:
            async with self._pool.acquire() as conn:
                await conn.execute("SELECT 1")
                return True
        except (OSError, TimeoutError, asyncpg.PostgresError):
            return False


class RedisCheck:
    name = "redis"

    def __init__(self, client: aioredis.Redis) -> None:
        self._client = client

    async def check(self) -> bool:
        try:
            return bool(await self._client.ping())
        except (OSError, TimeoutError, aioredis.RedisError):
            return False


class HealthMonitor:
    # One check per dependency runs at a time, so a flood of health calls can't use up the pools.
    def __init__(self, checks: Sequence[HealthCheck]) -> None:
        self._checks = checks
        self._running: dict[str, asyncio.Task[bool]] = {}

    def _task(self, check: HealthCheck) -> asyncio.Task[bool]:
        task = self._running.get(check.name)
        if task is None or task.done():
            task = self._running[check.name] = asyncio.create_task(check.check())
        return task

    async def status(self) -> dict[str, bool]:
        tasks = {c.name: self._task(c) for c in self._checks}
        done, _ = await asyncio.wait(tasks.values(), timeout=CHECK_TIMEOUT_S)
        return {name: task in done and task.result() for name, task in tasks.items()}
