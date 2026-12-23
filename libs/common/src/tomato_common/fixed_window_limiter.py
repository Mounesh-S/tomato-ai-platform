import time
from dataclasses import dataclass

import redis.asyncio as aioredis


@dataclass(frozen=True, slots=True)
class LimitCheck:
    allowed: bool
    retry_after_s: int
    counter_key: str


class FixedWindowLimiter:
    # Counts calls per caller in fixed time windows in Redis, so every worker shares the count.
    def __init__(self, redis_client: aioredis.Redis, name: str, max_calls: int, window_s: int) -> None:
        self._redis_client = redis_client
        self._name = name
        self._max_calls = max_calls
        self._window_s = window_s

    async def check(self, caller_id: str) -> LimitCheck:
        now_s = int(time.time())
        window_number = now_s // self._window_s
        counter_key = f"limit:{self._name}:{caller_id}:{window_number}"
        pipeline = self._redis_client.pipeline(transaction=True)
        pipeline.incr(counter_key)
        pipeline.expire(counter_key, self._window_s, nx=True)
        call_count, _ = await pipeline.execute()
        retry_after_s = (window_number + 1) * self._window_s - now_s
        return LimitCheck(allowed=call_count <= self._max_calls, retry_after_s=retry_after_s, counter_key=counter_key)

    async def give_back(self, limit_check: LimitCheck) -> None:
        # For calls that turned out fine, like a correct login: only failures should use up the limit.
        await self._redis_client.decr(limit_check.counter_key)
