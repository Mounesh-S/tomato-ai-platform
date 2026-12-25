import fakeredis
import pytest

from gateway.errors import GatewayError
from gateway.limits.platform_spend_cap import PlatformSpendCap
from tomato_common.routing_names import platform_spend_key, utc_day


async def test_requests_stop_once_the_day_is_spent_and_say_when_it_resets() -> None:
    redis_client = fakeredis.FakeAsyncRedis()
    cap = PlatformSpendCap(redis_client, daily_budget_inr=1.0)
    await cap.check()

    cap.add_in_background(600_000)
    cap.add_in_background(500_000)
    await cap.wait_for_adds()

    with pytest.raises(GatewayError) as refused:
        await cap.check()
    assert (refused.value.status_code, refused.value.error_type) == (429, "platform_daily_budget_exceeded")
    assert 0 < int(refused.value.headers["Retry-After"]) <= 86_401
    assert cap.reached_when_last_checked


async def test_spend_is_shared_by_every_gateway_through_redis() -> None:
    redis_client = fakeredis.FakeAsyncRedis()
    first_gateway, second_gateway = (PlatformSpendCap(redis_client, daily_budget_inr=1.0) for _ in range(2))

    first_gateway.add_in_background(1_000_000)
    await first_gateway.wait_for_adds()

    assert await second_gateway.is_reached()


async def test_a_zero_budget_means_no_cap_and_no_redis_calls() -> None:
    cap = PlatformSpendCap(redis_client=None, daily_budget_inr=0)  # type: ignore[arg-type]
    cap.add_in_background(10**12)
    await cap.check()
    assert not cap.reached_when_last_checked


async def test_the_admin_dashboard_reads_the_same_counter_the_cap_writes() -> None:
    redis_client = fakeredis.FakeAsyncRedis()
    cap = PlatformSpendCap(redis_client, daily_budget_inr=1.0)
    cap.add_in_background(250_000)
    await cap.wait_for_adds()
    assert int(await redis_client.get(platform_spend_key(utc_day()))) == 250_000
