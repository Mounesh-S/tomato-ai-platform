import datetime
import uuid

import fakeredis
import pytest

from gateway.errors import GatewayError
from gateway.limits.usage_ledger import MonthSpend
from gateway.limits.usage_limiter import SpendHold, UsageLimiter
from tests.unit.helpers import make_team


class FakeLedger:
    def __init__(self, month_spend: MonthSpend) -> None:
        self.month_spend = month_spend
        self.lookups = 0

    async def team_spend_since(self, team_id: uuid.UUID, month_start: datetime.datetime) -> MonthSpend:
        self.lookups += 1
        return self.month_spend


def hold(
    worst_case_tokens: int, worst_case_micro_inr: int, prompt_tokens: int = 0, prompt_micro_inr: int = 0
) -> SpendHold:
    return SpendHold(prompt_tokens, prompt_micro_inr, worst_case_tokens, worst_case_micro_inr)


def make_limiter(ledger: FakeLedger | None = None) -> UsageLimiter:
    return UsageLimiter(fakeredis.FakeAsyncRedis(), ledger or FakeLedger(MonthSpend(0, 0)), reservation_ttl_s=300)  # type: ignore[arg-type]


async def test_requests_per_minute_limit_gives_clear_429() -> None:
    limiter, team = make_limiter(), make_team(rpm=2)
    first = await limiter.reserve("r1", team, hold(10, 10))
    await limiter.reserve("r2", team, hold(10, 10))
    assert first.remaining_requests == 1
    with pytest.raises(GatewayError) as raised:
        await limiter.reserve("r3", team, hold(10, 10))
    assert raised.value.status_code == 429
    assert raised.value.error_type == "rate_limit_exceeded"
    assert int(raised.value.headers["Retry-After"]) >= 1


async def test_money_budget_blocks_when_spent_and_says_how_much() -> None:
    limiter, team = make_limiter(), make_team(budget_paise=100)  # ₹1.00
    reservation = await limiter.reserve("r1", team, hold(10, 600_000))
    limiter.settle_in_background(reservation, 10, 1_000_000)
    await limiter.wait_for_settlements()
    with pytest.raises(GatewayError) as raised:
        await limiter.reserve("r2", team, hold(10, 1))
    assert raised.value.error_type == "budget_exceeded"
    assert "₹1.00 of ₹1.00" in raised.value.message


async def test_small_budget_still_allows_the_first_request() -> None:
    limiter, team = make_limiter(), make_team(budget_paise=1)  # ₹0.01, less than one worst-case reservation
    await limiter.reserve("r1", team, hold(1024, 600_000))


async def test_zero_budget_blocks_immediately() -> None:
    with pytest.raises(GatewayError):
        await make_limiter().reserve("r1", make_team(budget_paise=0), hold(1, 1))


async def test_reservations_count_until_settled() -> None:
    limiter, team = make_limiter(), make_team(token_budget=100)
    reservation = await limiter.reserve("r1", team, hold(100, 0))
    with pytest.raises(GatewayError):
        await limiter.reserve("r2", team, hold(30, 0))  # 100 reserved in flight uses the whole budget
    limiter.settle_in_background(reservation, 20, 0)
    await limiter.wait_for_settlements()
    await limiter.reserve("r3", team, hold(30, 0))  # only 20 really spent


async def test_lost_totals_are_rebuilt_from_the_ledger() -> None:
    ledger = FakeLedger(MonthSpend(spent_tokens=100, spent_micro_inr=0))
    limiter, team = make_limiter(ledger), make_team(token_budget=100)
    with pytest.raises(GatewayError):
        await limiter.reserve("r1", team, hold(10, 0))
    assert ledger.lookups == 1


async def test_settling_a_reservation_from_before_a_rebuild_keeps_reserved_at_zero() -> None:
    redis_client = fakeredis.FakeAsyncRedis()
    limiter, team = UsageLimiter(redis_client, FakeLedger(MonthSpend(0, 0)), 300), make_team(token_budget=100)  # type: ignore[arg-type]
    old_reservation = await limiter.reserve("r1", team, hold(60, 0))
    totals_key = f"budget:{team.team_id}:{old_reservation.month}:totals"
    await redis_client.delete(totals_key)
    await limiter.reserve("r2", team, hold(10, 0))  # rebuilds the totals
    limiter.settle_in_background(old_reservation, 5, 0)
    await limiter.wait_for_settlements()
    assert int(await redis_client.hget(totals_key, "reserved_tokens")) == 10


async def test_team_without_budgets_only_counts_requests() -> None:
    ledger = FakeLedger(MonthSpend(0, 0))
    limiter = make_limiter(ledger)
    await limiter.reserve("r1", make_team(), hold(1_000_000, 1_000_000))
    assert ledger.lookups == 0


async def test_a_prompt_that_alone_does_not_fit_is_refused_even_as_the_first_request() -> None:
    limiter, team = make_limiter(), make_team(budget_paise=1)  # ₹0.01
    with pytest.raises(GatewayError) as raised:
        await limiter.reserve("r1", team, hold(300_000, 1_100_000, prompt_tokens=250_000, prompt_micro_inr=1_000_000))
    assert "prompt alone" in raised.value.message
    assert int(raised.value.headers["Retry-After"]) > 3600


async def test_holds_of_running_requests_ask_for_a_short_retry_not_next_month() -> None:
    limiter, team = make_limiter(), make_team(budget_paise=100)  # ₹1.00
    await limiter.reserve("r1", team, hold(1024, 900_000))
    with pytest.raises(GatewayError) as raised:
        await limiter.reserve("r2", team, hold(1024, 900_000, prompt_micro_inr=200_000))
    assert "still running" in raised.value.message
    assert raised.value.headers["Retry-After"] == "2"
