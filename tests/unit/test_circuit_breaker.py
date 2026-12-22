import asyncio

import fakeredis

from gateway.routing.circuit_breaker import NORMAL_PERMIT, BreakerSettings, BreakerState, CircuitBreaker

MODEL_ID = "model-a"
SHORT_OPEN_S = 0.3


async def started_breaker(open_s: float = 30.0) -> CircuitBreaker:
    settings = BreakerSettings(window_s=30, min_requests=4, failure_ratio=0.5, open_s=open_s)
    breaker = CircuitBreaker(fakeredis.FakeAsyncRedis(), [MODEL_ID], settings)
    await breaker.start()
    return breaker


async def record_and_wait(breaker: CircuitBreaker, succeeded: bool) -> None:
    permit = await breaker.request_permit(MODEL_ID)
    assert permit is not None
    breaker.record_result(MODEL_ID, succeeded, permit)
    # stop() waits for background records; start() reloads the state from Redis.
    await breaker.stop()
    await breaker.start()


async def test_opens_after_enough_failures() -> None:
    breaker = await started_breaker()
    for _ in range(3):
        await record_and_wait(breaker, succeeded=False)
    assert breaker.state_of(MODEL_ID) is BreakerState.CLOSED  # below min_requests
    await record_and_wait(breaker, succeeded=False)
    assert breaker.state_of(MODEL_ID) is BreakerState.OPEN
    assert await breaker.request_permit(MODEL_ID) is None
    await breaker.stop()


async def test_stays_closed_when_most_calls_succeed() -> None:
    breaker = await started_breaker()
    for succeeded in (True, True, True, False, True):
        await record_and_wait(breaker, succeeded=succeeded)
    assert breaker.state_of(MODEL_ID) is BreakerState.CLOSED
    await breaker.stop()


async def test_half_open_allows_one_probe_and_its_success_closes() -> None:
    breaker = await started_breaker(open_s=0.0)
    for _ in range(4):
        await record_and_wait(breaker, succeeded=False)
    probe_permit = await breaker.request_permit(MODEL_ID)
    assert probe_permit is not None
    assert probe_permit.probe_id is not None
    assert await breaker.request_permit(MODEL_ID) is None  # only one probe at a time
    breaker.record_result(MODEL_ID, True, probe_permit)
    await breaker.stop()
    await breaker.start()
    assert breaker.state_of(MODEL_ID) is BreakerState.CLOSED
    await breaker.stop()


async def open_breaker_ready_for_probe() -> CircuitBreaker:
    breaker = await started_breaker(open_s=SHORT_OPEN_S)
    for _ in range(4):
        await record_and_wait(breaker, succeeded=False)
    await asyncio.sleep(SHORT_OPEN_S)
    return breaker


async def test_late_normal_result_cannot_close_half_open_breaker() -> None:
    breaker = await open_breaker_ready_for_probe()
    probe_permit = await breaker.request_permit(MODEL_ID)
    assert probe_permit is not None
    assert probe_permit.probe_id is not None
    breaker.record_result(MODEL_ID, True, NORMAL_PERMIT)  # a request that started before the breaker opened
    await breaker.stop()
    await breaker.start()
    assert breaker.state_of(MODEL_ID) is not BreakerState.CLOSED
    await breaker.stop()


async def test_failed_probe_opens_breaker_again() -> None:
    breaker = await open_breaker_ready_for_probe()
    probe_permit = await breaker.request_permit(MODEL_ID)
    assert probe_permit is not None
    assert probe_permit.probe_id is not None
    breaker.record_result(MODEL_ID, False, probe_permit)
    await breaker.stop()
    await breaker.start()
    assert breaker.state_of(MODEL_ID) is BreakerState.OPEN
    await breaker.stop()
