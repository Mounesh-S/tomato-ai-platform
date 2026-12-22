from typing import Protocol

import asyncpg
import redis.asyncio as aioredis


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
