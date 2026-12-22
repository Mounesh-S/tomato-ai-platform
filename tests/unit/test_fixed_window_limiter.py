import fakeredis

from tomato_common.fixed_window_limiter import FixedWindowLimiter


async def test_blocks_after_limit_and_counts_each_caller_separately() -> None:
    limiter = FixedWindowLimiter(fakeredis.FakeAsyncRedis(), "test", max_calls=2, window_s=3600)
    results = [(await limiter.check("1.2.3.4")).allowed for _ in range(3)]
    assert results == [True, True, False]
    assert (await limiter.check("5.6.7.8")).allowed
    blocked = await limiter.check("1.2.3.4")
    assert 0 < blocked.retry_after_s <= 3600
