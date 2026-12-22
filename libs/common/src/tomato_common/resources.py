from dataclasses import dataclass
from typing import Self

import asyncpg
import redis.asyncio as aioredis

from tomato_common.health import HealthCheck, PostgresCheck, RedisCheck
from tomato_common.settings import Settings

# Fail fast instead of hanging requests when Postgres or Redis stalls.
DB_TIMEOUT_S = 5.0
REDIS_TIMEOUT_S = 2.0
REDIS_MAX_CONNECTIONS = 50
# Re-check idle Redis sockets so a Redis restart doesn't leave dead connections in the pool.
REDIS_HEALTH_CHECK_INTERVAL_S = 30


@dataclass(frozen=True, slots=True)
class Resources:
    db: asyncpg.Pool
    redis: aioredis.Redis

    @classmethod
    async def open(cls, settings: Settings, db_pool_size: int) -> Self:
        db = await asyncpg.create_pool(
            host=settings.db_host,
            port=settings.db_port,
            database=settings.db_name,
            user=settings.db_user,
            password=settings.db_password.get_secret_value(),
            min_size=1,
            max_size=db_pool_size,
            command_timeout=DB_TIMEOUT_S,
        )
        try:
            redis = aioredis.Redis(
                host=settings.redis_host,
                port=settings.redis_port,
                username=settings.redis_user,
                password=settings.redis_password.get_secret_value(),
                socket_connect_timeout=REDIS_TIMEOUT_S,
                socket_timeout=REDIS_TIMEOUT_S,
                max_connections=REDIS_MAX_CONNECTIONS,
                health_check_interval=REDIS_HEALTH_CHECK_INTERVAL_S,
            )
        except BaseException:
            await db.close()
            raise
        return cls(db=db, redis=redis)

    async def close(self) -> None:
        try:
            await self.redis.aclose()
        finally:
            await self.db.close()

    def health_checks(self) -> list[HealthCheck]:
        return [PostgresCheck(self.db), RedisCheck(self.redis)]
