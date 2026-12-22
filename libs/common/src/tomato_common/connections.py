from dataclasses import dataclass
from typing import Self

import asyncpg
import redis.asyncio as aioredis

from tomato_common.health import HealthCheck, PostgresHealthCheck, RedisHealthCheck
from tomato_common.settings import Settings

# Fail fast instead of hanging requests when Postgres or Redis stalls.
POSTGRES_QUERY_TIMEOUT_S = 5.0
REDIS_SOCKET_TIMEOUT_S = 2.0
REDIS_MAX_CONNECTIONS = 50
# Re-check idle Redis sockets so a Redis restart doesn't leave dead connections in the pool.
REDIS_IDLE_CHECK_INTERVAL_S = 30


@dataclass(frozen=True, slots=True)
class Connections:
    postgres_pool: asyncpg.Pool
    redis_client: aioredis.Redis

    @classmethod
    async def open(cls, settings: Settings, postgres_pool_size: int) -> Self:
        postgres_pool = await asyncpg.create_pool(
            **settings.postgres_connect_args(),
            min_size=1,
            max_size=postgres_pool_size,
            command_timeout=POSTGRES_QUERY_TIMEOUT_S,
        )
        try:
            redis_client = aioredis.Redis(
                host=settings.redis_host,
                port=settings.redis_port,
                username=settings.redis_user,
                password=settings.redis_password.get_secret_value(),
                socket_connect_timeout=REDIS_SOCKET_TIMEOUT_S,
                socket_timeout=REDIS_SOCKET_TIMEOUT_S,
                max_connections=REDIS_MAX_CONNECTIONS,
                health_check_interval=REDIS_IDLE_CHECK_INTERVAL_S,
            )
        except BaseException:
            await postgres_pool.close()
            raise
        return cls(postgres_pool=postgres_pool, redis_client=redis_client)

    async def close(self) -> None:
        try:
            await self.redis_client.aclose()
        finally:
            await self.postgres_pool.close()

    def health_checks(self) -> list[HealthCheck]:
        return [PostgresHealthCheck(self.postgres_pool), RedisHealthCheck(self.redis_client)]
