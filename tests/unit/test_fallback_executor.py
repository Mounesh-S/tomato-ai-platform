import asyncio
import time

import fakeredis
import pytest

from gateway.errors import GatewayError
from gateway.providers.base import ChatBody, ChunkStream, ProviderAdapter, ProviderError
from gateway.routing.circuit_breaker import BreakerSettings, CircuitBreaker
from gateway.routing.fallback_executor import AttemptOutcome, ExecutionReport, FallbackExecutor
from gateway.routing.latency import LatencyTracker
from tests.unit.helpers import ScriptedProvider, make_model, make_route, provider_error
from tomato_common.provider_catalog import ModelConfig

ALPHA_SMALL = make_model("alpha-small", "alpha")
ALPHA_LARGE = make_model("alpha-large", "alpha")
BETA = make_model("beta", "beta")
CHAT_BODY: ChatBody = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}


def build_executor(*providers: ProviderAdapter, first_chunk_timeout_s: float = 5.0) -> FallbackExecutor:
    breaker = CircuitBreaker(
        fakeredis.FakeAsyncRedis(),
        [ALPHA_SMALL.id, ALPHA_LARGE.id, BETA.id],
        BreakerSettings(window_s=30, min_requests=100, failure_ratio=0.5, open_s=30),
    )
    return FallbackExecutor(
        {provider.name: provider for provider in providers},
        breaker,
        LatencyTracker(),
        request_deadline_s=30,
        first_chunk_timeout_s=first_chunk_timeout_s,
    )


async def test_first_model_succeeds() -> None:
    alpha = ScriptedProvider("alpha")
    report = ExecutionReport()
    completion = await build_executor(alpha, ScriptedProvider("beta")).complete(
        CHAT_BODY, [ALPHA_SMALL, BETA], make_route(), frozenset(), report
    )
    assert completion["model"] == "alpha-small"
    assert not report.used_fallback


async def test_server_error_is_retried_then_provider_is_skipped() -> None:
    alpha = ScriptedProvider("alpha", [provider_error("alpha", 502), provider_error("alpha", 502)])
    beta = ScriptedProvider("beta")
    report = ExecutionReport()
    completion = await build_executor(alpha, beta).complete(
        CHAT_BODY, [ALPHA_SMALL, ALPHA_LARGE, BETA], make_route(max_retries=1), frozenset(), report
    )
    # One retry on alpha-small, then alpha-large is skipped because the whole provider is down.
    assert alpha.called_models == ["alpha-small", "alpha-small"]
    assert completion["model"] == "beta"
    assert report.used_fallback


async def test_rate_limit_moves_to_next_model_of_same_provider() -> None:
    alpha = ScriptedProvider("alpha", [provider_error("alpha", 429)])
    completion = await build_executor(alpha, ScriptedProvider("beta")).complete(
        CHAT_BODY, [ALPHA_SMALL, ALPHA_LARGE, BETA], make_route(), frozenset(), ExecutionReport()
    )
    assert alpha.called_models == ["alpha-small", "alpha-large"]
    assert completion["model"] == "alpha-large"


async def test_an_overloaded_model_moves_to_next_model_of_same_provider() -> None:
    alpha = ScriptedProvider("alpha", [provider_error("alpha", 503)])
    completion = await build_executor(alpha, ScriptedProvider("beta")).complete(
        CHAT_BODY, [ALPHA_SMALL, ALPHA_LARGE, BETA], make_route(max_retries=1), frozenset(), ExecutionReport()
    )
    assert alpha.called_models == ["alpha-small", "alpha-large"]
    assert completion["model"] == "alpha-large"


async def test_bad_request_goes_back_to_caller_without_fallback() -> None:
    beta = ScriptedProvider("beta")
    executor = build_executor(ScriptedProvider("alpha", [provider_error("alpha", 400)]), beta)
    with pytest.raises(GatewayError) as raised:
        await executor.complete(CHAT_BODY, [ALPHA_SMALL, BETA], make_route(), frozenset(), ExecutionReport())
    assert raised.value.status_code == 400
    assert beta.called_models == []


async def test_chaos_provider_is_never_called() -> None:
    alpha = ScriptedProvider("alpha")
    report = ExecutionReport()
    completion = await build_executor(alpha, ScriptedProvider("beta")).complete(
        CHAT_BODY, [ALPHA_SMALL, BETA], make_route(), frozenset({"alpha"}), report
    )
    assert alpha.called_models == []
    assert completion["model"] == "beta"
    assert report.attempts[0].outcome is AttemptOutcome.CHAOS


async def test_all_providers_failing_returns_503() -> None:
    executor = build_executor(ScriptedProvider("alpha"), ScriptedProvider("beta"))
    report = ExecutionReport()
    with pytest.raises(GatewayError) as raised:
        await executor.complete(CHAT_BODY, [ALPHA_SMALL, BETA], make_route(), frozenset({"alpha", "beta"}), report)
    assert raised.value.status_code == 503
    # The caller's report keeps every attempt, so the failed request's trace can show them.
    assert [attempt.provider_name for attempt in report.attempts] == ["alpha", "beta"]


class HangingProvider(ScriptedProvider):
    async def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream:
        await asyncio.sleep(60)
        yield {}


async def test_stream_falls_back_when_first_chunk_is_too_slow() -> None:
    executor = build_executor(HangingProvider("alpha"), ScriptedProvider("beta"), first_chunk_timeout_s=0.05)
    report = ExecutionReport()
    first_chunk, chunk_stream = await executor.start_stream(
        CHAT_BODY, [ALPHA_SMALL, BETA], make_route(max_retries=0), frozenset(), report
    )
    await chunk_stream.aclose()
    assert first_chunk["model"] == "beta"
    assert report.attempts[0].outcome is AttemptOutcome.FAILED


async def test_a_timed_out_model_is_not_retried_so_the_next_provider_gets_the_time() -> None:
    alpha = ScriptedProvider("alpha", [ProviderError("alpha", "timed out", timed_out=True)])
    beta = ScriptedProvider("beta")
    report = ExecutionReport()
    completion = await build_executor(alpha, beta).complete(
        CHAT_BODY, [ALPHA_SMALL, BETA], make_route(max_retries=2), frozenset(), report
    )
    assert alpha.called_models == ["alpha-small"]
    assert completion["model"] == "beta"


async def test_a_hung_stream_costs_one_first_chunk_wait_even_with_retries_left() -> None:
    hanging = HangingProvider("alpha")
    executor = build_executor(hanging, ScriptedProvider("beta"), first_chunk_timeout_s=0.2)
    started_at = time.monotonic()
    first_chunk, chunk_stream = await executor.start_stream(
        CHAT_BODY, [ALPHA_SMALL, BETA], make_route(max_retries=2), frozenset(), ExecutionReport()
    )
    await chunk_stream.aclose()
    assert first_chunk["model"] == "beta"
    assert time.monotonic() - started_at < 0.4
