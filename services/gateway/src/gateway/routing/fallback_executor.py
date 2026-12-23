import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum

from gateway.errors import GatewayError
from gateway.providers.base import ChatBody, ChunkStream, FailureScope, ProviderAdapter, ProviderError
from gateway.routing.circuit_breaker import CallPermit, CircuitBreaker
from gateway.routing.latency import LatencyKind, LatencyTracker
from gateway.team_lookup import RoutePolicy
from tomato_common.provider_catalog import ModelConfig

BACKOFF_BASE_S = 0.2
BACKOFF_JITTER_S = 0.1
# A provider asking us to wait longer than this counts as down for this request.
MAX_RETRY_WAIT_S = 2.0
MAX_ERROR_LENGTH = 300


class AttemptOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CHAOS = "chaos"
    CIRCUIT_OPEN = "circuit_open"


@dataclass(frozen=True, slots=True)
class Attempt:
    provider_name: str
    model_id: str
    outcome: AttemptOutcome
    duration_ms: float = 0.0
    status_code: int | None = None
    error_message: str | None = None


@dataclass(slots=True)
class ExecutionReport:
    final_model: ModelConfig | None = None
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def answering_model(self) -> ModelConfig:
        if self.final_model is None:
            raise RuntimeError("no model has answered this request")
        return self.final_model

    @property
    def used_fallback(self) -> bool:
        return any(attempt.outcome is not AttemptOutcome.SUCCEEDED for attempt in self.attempts)


@dataclass(frozen=True, slots=True)
class ModelFailure:
    # False when only this model failed (404, 429): other models of the same provider may still work.
    skip_whole_provider: bool


StreamStart = tuple[ChatBody, ChunkStream]


def wait_before_retry_s(retry_number: int, retry_after_s: float | None) -> float | None:
    # None means: don't retry this model, move on.
    if retry_after_s is not None:
        return retry_after_s if retry_after_s <= MAX_RETRY_WAIT_S else None
    return BACKOFF_BASE_S * 2.0**retry_number + random.uniform(0, BACKOFF_JITTER_S)  # noqa: S311 - jitter, not security


class FallbackExecutor:
    def __init__(
        self,
        provider_adapters: dict[str, ProviderAdapter],
        circuit_breaker: CircuitBreaker,
        latency_tracker: LatencyTracker,
        request_deadline_s: float,
        first_chunk_timeout_s: float,
    ) -> None:
        self._provider_adapters = provider_adapters
        self._circuit_breaker = circuit_breaker
        self._latency_tracker = latency_tracker
        self._request_deadline_s = request_deadline_s
        self._first_chunk_timeout_s = first_chunk_timeout_s

    async def complete(
        self,
        chat_body: ChatBody,
        planned_models: list[ModelConfig],
        route: RoutePolicy,
        chaos_providers: frozenset[str],
        report: ExecutionReport,
    ) -> ChatBody:
        async def call_complete(adapter: ProviderAdapter, model: ModelConfig, timeout_s: float) -> ChatBody:
            return await adapter.complete(chat_body, model, timeout_s)

        return await self._try_in_order(
            planned_models, route, chaos_providers, call_complete, LatencyKind.FULL_ANSWER, report
        )

    async def start_stream(
        self,
        chat_body: ChatBody,
        planned_models: list[ModelConfig],
        route: RoutePolicy,
        chaos_providers: frozenset[str],
        report: ExecutionReport,
    ) -> StreamStart:
        # Falling back is only possible until the first chunk arrives; after that we are committed.
        async def call_stream(adapter: ProviderAdapter, model: ModelConfig, timeout_s: float) -> StreamStart:
            chunk_stream = adapter.stream(chat_body, model, timeout_s)
            try:
                # A hung provider must not hold the user for the whole timeout before we move on.
                async with asyncio.timeout(min(timeout_s, self._first_chunk_timeout_s)):
                    first_chunk = await anext(chunk_stream)
            except StopAsyncIteration as error:
                raise ProviderError(adapter.name, "stream ended before any data") from error
            except TimeoutError as error:
                await chunk_stream.aclose()
                raise ProviderError(adapter.name, "no first chunk in time", timed_out=True) from error
            except BaseException:
                await chunk_stream.aclose()
                raise
            return first_chunk, chunk_stream

        return await self._try_in_order(
            planned_models, route, chaos_providers, call_stream, LatencyKind.FIRST_CHUNK, report
        )

    async def _try_in_order[CallResult](
        self,
        planned_models: list[ModelConfig],
        route: RoutePolicy,
        chaos_providers: frozenset[str],
        provider_call: Callable[[ProviderAdapter, ModelConfig, float], Awaitable[CallResult]],
        latency_kind: LatencyKind,
        report: ExecutionReport,
    ) -> CallResult:
        # The caller owns the report, so attempts are kept even when every provider fails.
        if not planned_models:
            raise GatewayError(503, "no_provider_available", "No enabled provider can serve this request")
        deadline = time.monotonic() + self._request_deadline_s
        failed_providers: set[str] = set()

        for model in planned_models:
            if model.provider in failed_providers:
                continue
            if model.provider in chaos_providers:
                # A simulated outage: never counted by the breaker, so tests can't hurt real traffic.
                report.attempts.append(
                    Attempt(model.provider, model.id, AttemptOutcome.CHAOS, error_message="chaos header")
                )
                failed_providers.add(model.provider)
                continue
            permit = await self._circuit_breaker.request_permit(model.id)
            if permit is None:
                report.attempts.append(Attempt(model.provider, model.id, AttemptOutcome.CIRCUIT_OPEN))
                continue

            outcome = await self._try_model(model, permit, route, deadline, provider_call, latency_kind, report)
            if not isinstance(outcome, ModelFailure):
                return outcome
            if outcome.skip_whole_provider:
                failed_providers.add(model.provider)

        tried = ", ".join(f"{a.provider_name}/{a.model_id}: {a.outcome}" for a in report.attempts)
        raise GatewayError(503, "all_providers_failed", f"All providers failed (tried {tried})")

    async def _try_model[CallResult](
        self,
        model: ModelConfig,
        permit: CallPermit,
        route: RoutePolicy,
        deadline: float,
        provider_call: Callable[[ProviderAdapter, ModelConfig, float], Awaitable[CallResult]],
        latency_kind: LatencyKind,
        report: ExecutionReport,
    ) -> CallResult | ModelFailure:
        adapter = self._provider_adapters[model.provider]
        for retry_number in range(route.max_retries + 1):
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                raise GatewayError(504, "deadline_exceeded", "The request took too long across all providers")
            started_at = time.monotonic()
            try:
                result = await provider_call(adapter, model, min(route.timeout_s, remaining_s))
            except ProviderError as error:
                report.attempts.append(
                    Attempt(
                        model.provider,
                        model.id,
                        AttemptOutcome.FAILED,
                        (time.monotonic() - started_at) * 1000,
                        error.status_code,
                        str(error)[:MAX_ERROR_LENGTH],
                    )
                )
                if error.scope is FailureScope.CLIENT:
                    # The provider is fine; the request itself is wrong, so no other provider will take it.
                    self._circuit_breaker.record_result(model.id, True, permit)
                    raise GatewayError(error.status_code or 400, "invalid_request_error", str(error)) from error
                self._circuit_breaker.record_result(model.id, False, permit)
                wait_s = wait_before_retry_s(retry_number, error.retry_after_s)
                # A model that hung once will likely hang again; retrying it would spend the time the next one needs.
                retry_same_model = (
                    error.scope is FailureScope.PROVIDER
                    and error.is_transient
                    and not error.timed_out
                    and retry_number < route.max_retries
                    and wait_s is not None
                    and permit.probe_id is None
                )
                if not retry_same_model or wait_s is None:
                    return ModelFailure(skip_whole_provider=error.scope is FailureScope.PROVIDER)
                await asyncio.sleep(min(wait_s, max(0.0, deadline - time.monotonic())))
                continue

            latency_s = time.monotonic() - started_at
            self._circuit_breaker.record_result(model.id, True, permit)
            self._latency_tracker.record_latency(latency_kind, model.id, latency_s)
            report.attempts.append(Attempt(model.provider, model.id, AttemptOutcome.SUCCEEDED, latency_s * 1000))
            report.final_model = model
            return result
        return ModelFailure(skip_whole_provider=True)
