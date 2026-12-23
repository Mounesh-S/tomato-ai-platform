import asyncio
import datetime
import logging
import time

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from gateway.errors import GatewayError

logger = logging.getLogger("platform_spend_cap")

MICRO_INR_PER_INR = 1_000_000
# Read from Redis at most this often per gateway; between reads, local spend is added on top.
CHECK_INTERVAL_S = 1.0
KEY_TTL_S = 2 * 86_400


def seconds_until_tomorrow() -> int:
    now = datetime.datetime.now(datetime.UTC)
    tomorrow = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((tomorrow - now).total_seconds()) + 1


class PlatformSpendCap:
    # One ₹ limit per UTC day across every team, so a public demo can't run up the provider bill.
    # Soft on purpose: requests already running finish, so the day may end slightly over the cap.
    def __init__(self, redis_client: aioredis.Redis, daily_budget_inr: float) -> None:
        self._redis_client = redis_client
        self._daily_budget_micro_inr = round(daily_budget_inr * MICRO_INR_PER_INR)
        self._known_spend_micro_inr = 0
        self._known_day = ""
        self._checked_at = 0.0
        self._pending_adds: set[asyncio.Task[None]] = set()

    @property
    def enabled(self) -> bool:
        return self._daily_budget_micro_inr > 0

    @property
    def reached_when_last_checked(self) -> bool:
        # For callers that must not wait on Redis, like shadow sampling.
        return self.enabled and self._known_spend_micro_inr >= self._daily_budget_micro_inr

    async def is_reached(self) -> bool:
        if not self.enabled:
            return False
        day = today()
        if day != self._known_day or time.monotonic() - self._checked_at >= CHECK_INTERVAL_S:
            try:
                self._known_spend_micro_inr = int(await self._redis_client.get(spend_key(day)) or 0)
            except RedisError as error:
                # Redis trouble must not stop traffic; the per-team budgets still hold.
                logger.warning("could not read platform spend: %r", error)
            self._known_day, self._checked_at = day, time.monotonic()
        return self.reached_when_last_checked

    async def check(self) -> None:
        if await self.is_reached():
            raise GatewayError(
                429,
                "platform_daily_budget_exceeded",
                "The platform's spending limit for today is reached; it resets at 00:00 UTC",
                {"Retry-After": str(seconds_until_tomorrow())},
            )

    def add_in_background(self, cost_micro_inr: int) -> None:
        if not self.enabled or cost_micro_inr <= 0:
            return
        self._known_spend_micro_inr += cost_micro_inr
        add_task = asyncio.create_task(self._add(today(), cost_micro_inr))
        self._pending_adds.add(add_task)
        add_task.add_done_callback(self._pending_adds.discard)

    async def wait_for_adds(self) -> None:
        if self._pending_adds:
            await asyncio.gather(*self._pending_adds, return_exceptions=True)

    async def _add(self, day: str, cost_micro_inr: int) -> None:
        try:
            async with self._redis_client.pipeline(transaction=True) as pipeline:
                pipeline.incrby(spend_key(day), cost_micro_inr)
                pipeline.expire(spend_key(day), KEY_TTL_S)
                await pipeline.execute()
        except RedisError as error:
            logger.warning("could not record platform spend: %r", error)


def today() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")


def spend_key(day: str) -> str:
    return f"platform-spend:{day}"
