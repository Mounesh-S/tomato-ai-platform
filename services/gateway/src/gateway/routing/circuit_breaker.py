import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

import redis.asyncio as aioredis

from tomato_common.routing_names import breaker_state_key

logger = logging.getLogger("circuit_breaker")

SNAPSHOT_REFRESH_INTERVAL_S = 0.5
# A probe that never reports back (crashed worker) is replaced after this long.
PROBE_TIMEOUT_S = 30.0


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True, slots=True)
class BreakerSettings:
    window_s: int
    min_requests: int
    failure_ratio: float
    open_s: float


@dataclass(frozen=True, slots=True)
class CallPermit:
    # Set only for the single test call allowed through a half-open breaker.
    probe_id: str | None = None


NORMAL_PERMIT = CallPermit()

# KEYS[1]=state hash  ARGV: now_ms open_ms probe_id probe_timeout_ms
# Returns 0 = denied, 1 = granted as the probe, 2 = closed (normal traffic).
CLAIM_PROBE_SCRIPT = """
local state = redis.call('HGET', KEYS[1], 'state')
local now = tonumber(ARGV[1])
if state == 'open' then
  if now - tonumber(redis.call('HGET', KEYS[1], 'opened_at')) < tonumber(ARGV[2]) then return 0 end
elseif state == 'half_open' then
  if now - tonumber(redis.call('HGET', KEYS[1], 'probe_at')) < tonumber(ARGV[4]) then return 0 end
else
  return 2
end
redis.call('HSET', KEYS[1], 'state', 'half_open', 'probe', ARGV[3], 'probe_at', now)
return 1
"""

# KEYS[1]=state hash  KEYS[2]=window counters  ARGV: succeeded now_ms window_s min_requests failure_ratio probe_id
RECORD_RESULT_SCRIPT = """
local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
local succeeded = ARGV[1] == '1'
if state == 'half_open' then
  if ARGV[6] == '' or ARGV[6] ~= redis.call('HGET', KEYS[1], 'probe') then return end
  if succeeded then
    redis.call('DEL', KEYS[1], KEYS[2])
  else
    redis.call('HSET', KEYS[1], 'state', 'open', 'opened_at', ARGV[2])
    redis.call('HDEL', KEYS[1], 'probe', 'probe_at')
  end
  return
end
if state == 'open' then return end
redis.call('HINCRBY', KEYS[2], succeeded and 'ok' or 'fail', 1)
redis.call('EXPIRE', KEYS[2], ARGV[3], 'NX')
if not succeeded then
  local failures = tonumber(redis.call('HGET', KEYS[2], 'fail') or 0)
  local total = failures + tonumber(redis.call('HGET', KEYS[2], 'ok') or 0)
  if total >= tonumber(ARGV[4]) and failures / total >= tonumber(ARGV[5]) then
    redis.call('HSET', KEYS[1], 'state', 'open', 'opened_at', ARGV[2])
    redis.call('DEL', KEYS[2])
  end
end
"""


def now_ms() -> int:
    return int(time.time() * 1000)


class CircuitBreaker:
    # One breaker per model, shared by all gateway workers through Redis.
    # closed → open (too many failures) → half_open (exactly one probe) → closed, or open again.
    # Only the probe's own result can close a half-open breaker, so late results can't close it early.
    def __init__(self, redis_client: aioredis.Redis, model_ids: Iterable[str], settings: BreakerSettings) -> None:
        self._redis_client = redis_client
        self._model_ids = list(model_ids)
        self._settings = settings
        self._claim_probe = redis_client.register_script(CLAIM_PROBE_SCRIPT)
        self._record_result = redis_client.register_script(RECORD_RESULT_SCRIPT)
        # The hot path reads this local copy; Redis is asked only to claim a probe or record a result.
        self._state_snapshot: dict[str, tuple[BreakerState, float]] = {}
        self._refresh_task: asyncio.Task[None] | None = None
        self._pending_records: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        await self._refresh_snapshot()
        self._refresh_task = asyncio.create_task(self._refresh_forever())

    async def stop(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresh_task
        if self._pending_records:
            await asyncio.gather(*self._pending_records, return_exceptions=True)

    def state_of(self, model_id: str) -> BreakerState:
        state, opened_at_s = self._state_snapshot.get(model_id, (BreakerState.CLOSED, 0.0))
        if state is BreakerState.OPEN and time.time() - opened_at_s >= self._settings.open_s:
            return BreakerState.HALF_OPEN
        return state

    async def request_permit(self, model_id: str) -> CallPermit | None:
        # None means: skip this model for now.
        state = self.state_of(model_id)
        if state is BreakerState.CLOSED:
            return NORMAL_PERMIT
        if state is BreakerState.OPEN:
            return None
        probe_id = uuid.uuid4().hex
        claim_result = await self._claim_probe(
            keys=[self._state_key(model_id)],
            args=[now_ms(), int(self._settings.open_s * 1000), probe_id, int(PROBE_TIMEOUT_S * 1000)],
        )
        if claim_result == 0:
            return None
        return CallPermit(probe_id) if claim_result == 1 else NORMAL_PERMIT

    def record_result(self, model_id: str, succeeded: bool, permit: CallPermit) -> None:
        # Runs in the background so the response is never delayed by bookkeeping.
        record_task = asyncio.create_task(self._record_result_now(model_id, succeeded, permit))
        self._pending_records.add(record_task)
        record_task.add_done_callback(self._pending_records.discard)

    async def _record_result_now(self, model_id: str, succeeded: bool, permit: CallPermit) -> None:
        try:
            await self._record_result(
                keys=[self._state_key(model_id), self._window_key(model_id)],
                args=[
                    int(succeeded),
                    now_ms(),
                    self._settings.window_s,
                    self._settings.min_requests,
                    self._settings.failure_ratio,
                    permit.probe_id or "",
                ],
            )
            if not succeeded or permit.probe_id:
                await self._refresh_snapshot()
        except (OSError, aioredis.RedisError) as error:
            logger.warning("could not record breaker result for %s: %r", model_id, error)

    async def _refresh_forever(self) -> None:
        while True:
            await asyncio.sleep(SNAPSHOT_REFRESH_INTERVAL_S)
            try:
                await self._refresh_snapshot()
            except (OSError, aioredis.RedisError) as error:
                # Keep the last snapshot when Redis hiccups.
                logger.warning("could not refresh breaker states: %r", error)

    async def _refresh_snapshot(self) -> None:
        pipeline = self._redis_client.pipeline(transaction=False)
        for model_id in self._model_ids:
            pipeline.hmget(self._state_key(model_id), "state", "opened_at")
        stored_states = await pipeline.execute()
        self._state_snapshot = {
            model_id: (BreakerState((state or b"closed").decode()), float(opened_at_ms or 0) / 1000)
            for model_id, (state, opened_at_ms) in zip(self._model_ids, stored_states, strict=True)
        }

    @staticmethod
    def _state_key(model_id: str) -> str:
        return breaker_state_key(model_id)

    @staticmethod
    def _window_key(model_id: str) -> str:
        return f"breaker:{model_id}:window"
