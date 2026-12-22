import asyncio
import logging
from collections.abc import Sequence
from typing import Protocol

import asyncpg
import redis.asyncio as aioredis

logger = logging.getLogger("health")

MAX_CHECK_WAIT_S = 2.0


class HealthCheck(Protocol):
    name: str

    async def is_healthy(self) -> bool: ...


class PostgresHealthCheck:
    name = "postgres"

    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def is_healthy(self) -> bool:
        try:
            async with self._postgres_pool.acquire() as connection:
                await connection.execute("SELECT 1")
                return True
        except (OSError, TimeoutError, asyncpg.PostgresError):
            return False


class RedisHealthCheck:
    name = "redis"

    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._redis_client = redis_client

    async def is_healthy(self) -> bool:
        try:
            return bool(await self._redis_client.ping())
        except (OSError, TimeoutError, aioredis.RedisError):
            return False


class HealthMonitor:
    # One check per dependency runs at a time, so a flood of health calls can't use up the pools.
    def __init__(self, health_checks: Sequence[HealthCheck]) -> None:
        self._health_checks = health_checks
        self._checks_in_progress: dict[str, asyncio.Task[bool]] = {}

    def _start_or_reuse_check(self, health_check: HealthCheck) -> asyncio.Task[bool]:
        running_check = self._checks_in_progress.get(health_check.name)
        if running_check is None or running_check.done():
            running_check = asyncio.create_task(health_check.is_healthy())
            self._checks_in_progress[health_check.name] = running_check
        return running_check

    async def check_all(self) -> dict[str, bool]:
        running_checks = {check.name: self._start_or_reuse_check(check) for check in self._health_checks}
        finished, _ = await asyncio.wait(running_checks.values(), timeout=MAX_CHECK_WAIT_S)
        return {name: check in finished and _passed(name, check) for name, check in running_checks.items()}


def _passed(name: str, finished_check: asyncio.Task[bool]) -> bool:
    # A check that crashes means "unhealthy", never a 500 from the health page.
    error = finished_check.exception()
    if error is not None:
        logger.warning("health check %s crashed: %r", name, error)
        return False
    return finished_check.result()
