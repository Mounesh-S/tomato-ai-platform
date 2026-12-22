import asyncio
import datetime
import logging
import time
import uuid
from dataclasses import dataclass

import redis.asyncio as aioredis

from gateway.errors import GatewayError
from gateway.limits.usage_ledger import UsageLedger
from gateway.team_lookup import TeamContext

logger = logging.getLogger("usage_limiter")

RPM_WINDOW_MS = 60_000
NO_LIMIT = -1
MICRO_INR_PER_PAISA = 10_000
# Budget counters outlive their month a little, so late settlements still find them.
BUDGET_KEY_TTL_S = 40 * 24 * 3600

# KEYS: 1 rpm window (zset), 2 team month totals (hash), 3 reservation expiries (zset), 4 reservation sizes (hash)
# ARGV: 1 now_ms 2 rpm_limit 3 window_ms 4 request_id 5 token_budget 6 money_budget
#       7 reserve_tokens 8 reserve_micro_inr 9 reservation_expires_ms 10 key_ttl_s
# Returns {"ok", remaining_requests} | {"rpm", retry_after_ms} | {"tokens"|"money", spent} | {"missing"}
RESERVE_SCRIPT = """
local now = tonumber(ARGV[1])
local has_budget = tonumber(ARGV[5]) >= 0 or tonumber(ARGV[6]) >= 0
if has_budget and redis.call('EXISTS', KEYS[2]) == 0 then return {'missing'} end

redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[3]))
local used_requests = redis.call('ZCARD', KEYS[1])
if used_requests >= tonumber(ARGV[2]) then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {'rpm', tonumber(oldest[2]) + tonumber(ARGV[3]) - now}
end

if has_budget then
  for _, expired_id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[3], '-inf', now)) do
    local size = redis.call('HGET', KEYS[4], expired_id)
    if size then
      local tokens, micro = string.match(size, '(%d+):(%d+)')
      redis.call('HINCRBY', KEYS[2], 'reserved_tokens', -tonumber(tokens))
      redis.call('HINCRBY', KEYS[2], 'reserved_micro_inr', -tonumber(micro))
      redis.call('HDEL', KEYS[4], expired_id)
    end
    redis.call('ZREM', KEYS[3], expired_id)
  end
  local totals = redis.call('HMGET', KEYS[2],
    'spent_tokens', 'reserved_tokens', 'spent_micro_inr', 'reserved_micro_inr')
  local spent_tokens, spent_micro = tonumber(totals[1] or 0), tonumber(totals[3] or 0)
  local token_budget, money_budget = tonumber(ARGV[5]), tonumber(ARGV[6])
  if token_budget >= 0 and spent_tokens + tonumber(totals[2] or 0) >= token_budget then
    return {'tokens', spent_tokens}
  end
  if money_budget >= 0 and spent_micro + tonumber(totals[4] or 0) >= money_budget then
    return {'money', spent_micro}
  end
  redis.call('HINCRBY', KEYS[2], 'reserved_tokens', ARGV[7])
  redis.call('HINCRBY', KEYS[2], 'reserved_micro_inr', ARGV[8])
  redis.call('ZADD', KEYS[3], ARGV[9], ARGV[4])
  redis.call('HSET', KEYS[4], ARGV[4], ARGV[7] .. ':' .. ARGV[8])
  for i = 2, 4 do redis.call('EXPIRE', KEYS[i], ARGV[10]) end
end

redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('PEXPIRE', KEYS[1], ARGV[3])
return {'ok', tonumber(ARGV[2]) - used_requests - 1}
"""

# KEYS: 2-4 as above. ARGV: 1 request_id 2 spent_tokens 3 spent_micro_inr
SETTLE_SCRIPT = """
local size = redis.call('HGET', KEYS[3], ARGV[1])
if size then
  local tokens, micro = string.match(size, '(%d+):(%d+)')
  redis.call('HINCRBY', KEYS[1], 'reserved_tokens', -tonumber(tokens))
  redis.call('HINCRBY', KEYS[1], 'reserved_micro_inr', -tonumber(micro))
  redis.call('HDEL', KEYS[3], ARGV[1])
  redis.call('ZREM', KEYS[2], ARGV[1])
end
if redis.call('EXISTS', KEYS[1]) == 1 then
  redis.call('HINCRBY', KEYS[1], 'spent_tokens', ARGV[2])
  redis.call('HINCRBY', KEYS[1], 'spent_micro_inr', ARGV[3])
end
"""

# KEYS: 1 team month totals. ARGV: 1 spent_tokens 2 spent_micro_inr 3 key_ttl_s
REBUILD_TOTALS_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 0 then
  redis.call('HSET', KEYS[1], 'spent_tokens', ARGV[1], 'spent_micro_inr', ARGV[2],
             'reserved_tokens', 0, 'reserved_micro_inr', 0)
  redis.call('EXPIRE', KEYS[1], ARGV[3])
end
"""


@dataclass(frozen=True, slots=True)
class Reservation:
    request_id: str
    team: TeamContext
    month: str
    remaining_requests: int


def current_month() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def seconds_until_next_month() -> int:
    month_start = current_month()
    next_month = (month_start + datetime.timedelta(days=32)).replace(day=1)
    return int((next_month - datetime.datetime.now(datetime.UTC)).total_seconds()) + 1


def format_inr(micro_inr: int) -> str:
    rupees = micro_inr / 1_000_000
    return f"₹{rupees:,.2f}" if rupees >= 1 else f"₹{rupees:.4f}"


class UsageLimiter:
    # Per-key requests per minute and per-team monthly token and ₹ budgets, shared by all workers in Redis.
    # A request may start while spent + in-flight reservations are under budget; it reserves its worst
    # case so parallel requests can't slip past, then settles the real cost when it ends.
    def __init__(self, redis_client: aioredis.Redis, usage_ledger: UsageLedger, reservation_ttl_s: int) -> None:
        self._usage_ledger = usage_ledger
        self._reservation_ttl_s = reservation_ttl_s
        self._reserve = redis_client.register_script(RESERVE_SCRIPT)
        self._settle = redis_client.register_script(SETTLE_SCRIPT)
        self._rebuild_totals = redis_client.register_script(REBUILD_TOTALS_SCRIPT)
        self._pending_settlements: set[asyncio.Task[None]] = set()

    async def reserve(
        self, request_id: str, team: TeamContext, worst_case_tokens: int, worst_case_micro_inr: int
    ) -> Reservation:
        month_start = current_month()
        month = month_start.strftime("%Y-%m")
        reserve_result = await self._run_reserve(request_id, team, month, worst_case_tokens, worst_case_micro_inr)
        if reserve_result[0] == b"missing":
            # Redis lost this month's totals: rebuild them from the durable ledger, then try once more.
            month_spend = await self._usage_ledger.team_spend_since(team.team_id, month_start)
            await self._rebuild_totals(
                keys=[self._totals_key(team.team_id, month)],
                args=[month_spend.spent_tokens, month_spend.spent_micro_inr, BUDGET_KEY_TTL_S],
            )
            reserve_result = await self._run_reserve(request_id, team, month, worst_case_tokens, worst_case_micro_inr)
        outcome, value = reserve_result[0].decode(), int(reserve_result[1])
        if outcome == "ok":
            return Reservation(request_id, team, month, remaining_requests=value)
        raise self._limit_error(outcome, value, team)

    def settle_in_background(self, reservation: Reservation, spent_tokens: int, spent_micro_inr: int) -> None:
        # A background task, so settling also finishes when the client has already disconnected.
        settle_task = asyncio.create_task(self._settle_now(reservation, spent_tokens, spent_micro_inr))
        self._pending_settlements.add(settle_task)
        settle_task.add_done_callback(self._pending_settlements.discard)

    def release(self, reservation: Reservation) -> None:
        self.settle_in_background(reservation, 0, 0)

    async def wait_for_settlements(self) -> None:
        if self._pending_settlements:
            await asyncio.gather(*self._pending_settlements, return_exceptions=True)

    async def _run_reserve(
        self, request_id: str, team: TeamContext, month: str, worst_case_tokens: int, worst_case_micro_inr: int
    ) -> list[bytes]:
        now_ms = int(time.time() * 1000)
        money_budget = NO_LIMIT if team.budget_paise is None else team.budget_paise * MICRO_INR_PER_PAISA
        result: list[bytes] = await self._reserve(
            keys=[
                f"rpm:{team.api_key_id}",
                self._totals_key(team.team_id, month),
                f"budget:{team.team_id}:{month}:reservation_expiry",
                f"budget:{team.team_id}:{month}:reservation_size",
            ],
            args=[
                now_ms,
                team.rpm,
                RPM_WINDOW_MS,
                request_id,
                NO_LIMIT if team.token_budget is None else team.token_budget,
                money_budget,
                worst_case_tokens,
                worst_case_micro_inr,
                now_ms + self._reservation_ttl_s * 1000,
                BUDGET_KEY_TTL_S,
            ],
        )
        return result

    async def _settle_now(self, reservation: Reservation, spent_tokens: int, spent_micro_inr: int) -> None:
        team_id, month = reservation.team.team_id, reservation.month
        try:
            await self._settle(
                keys=[
                    self._totals_key(team_id, month),
                    f"budget:{team_id}:{month}:reservation_expiry",
                    f"budget:{team_id}:{month}:reservation_size",
                ],
                args=[reservation.request_id, spent_tokens, spent_micro_inr],
            )
        except (OSError, aioredis.RedisError) as error:
            # The reservation expires by itself; the ledger still has the real spend.
            logger.warning("could not settle request %s: %r", reservation.request_id, error)

    def _limit_error(self, outcome: str, value: int, team: TeamContext) -> GatewayError:
        if outcome == "rpm":
            retry_after_s = max(1, -(-value // 1000))
            return GatewayError(
                429,
                "rate_limit_exceeded",
                f"API key limit of {team.rpm} requests per minute reached",
                {
                    "Retry-After": str(retry_after_s),
                    "X-RateLimit-Limit-Requests": str(team.rpm),
                    "X-RateLimit-Remaining-Requests": "0",
                },
            )
        if outcome == "tokens":
            message = f"Team '{team.team_name}' used {value:,} of {team.token_budget:,} tokens this month"
        else:
            budget_micro_inr = (team.budget_paise or 0) * MICRO_INR_PER_PAISA
            message = f"Team '{team.team_name}' used {format_inr(value)} of {format_inr(budget_micro_inr)} this month"
        return GatewayError(429, "budget_exceeded", message, {"Retry-After": str(seconds_until_next_month())})

    @staticmethod
    def _totals_key(team_id: uuid.UUID, month: str) -> str:
        return f"budget:{team_id}:{month}:totals"
