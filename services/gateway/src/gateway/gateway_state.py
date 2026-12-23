from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, Request

from gateway.caching.response_cache import ResponseCache
from gateway.caching.text_embedder import FastEmbedTextEmbedder
from gateway.config_watcher import ConfigVersionWatcher
from gateway.limits.platform_spend_cap import PlatformSpendCap
from gateway.limits.usage_accounting import UsageAccounting
from gateway.limits.usage_ledger import UsageLedger
from gateway.limits.usage_limiter import UsageLimiter
from gateway.prompts.prompt_registry import PromptRegistry
from gateway.providers.base import ProviderAdapter
from gateway.providers.registry import build_provider_adapters
from gateway.routing.circuit_breaker import BreakerSettings, CircuitBreaker
from gateway.routing.fallback_executor import FallbackExecutor
from gateway.routing.latency import LatencyTracker
from gateway.routing.route_planner import RoutePlanner
from gateway.routing.shadow_runner import ShadowRunner
from gateway.team_lookup import TeamLookup
from gateway.tracing.trace_publisher import TracePublisher
from tomato_common.connections import Connections
from tomato_common.provider_catalog import ProviderCatalog, get_provider_catalog
from tomato_common.settings import get_settings


@dataclass(frozen=True, slots=True)
class GatewayState:
    provider_catalog: ProviderCatalog
    team_lookup: TeamLookup
    route_planner: RoutePlanner
    fallback_executor: FallbackExecutor
    usage_accounting: UsageAccounting
    trace_publisher: TracePublisher
    response_cache: ResponseCache
    prompt_registry: PromptRegistry
    cache_max_temperature: float
    provider_adapters: dict[str, ProviderAdapter]
    chaos_header_enabled: bool
    shadow_runner: ShadowRunner


@asynccontextmanager
async def set_up_gateway(app: FastAPI, connections: Connections) -> AsyncIterator[None]:
    settings = get_settings()
    provider_catalog = get_provider_catalog()
    provider_adapters = build_provider_adapters(provider_catalog, settings)
    latency_tracker = LatencyTracker()
    team_lookup = TeamLookup(connections.postgres_pool, settings.default_rpm, settings.key_cache_ttl_s)
    prompt_registry = PromptRegistry(connections.postgres_pool, settings.key_cache_ttl_s)

    def forget_cached_config() -> None:
        team_lookup.forget_all()
        prompt_registry.forget_all()

    config_watcher = ConfigVersionWatcher(
        connections.postgres_pool, settings.config_poll_interval_s, on_change=forget_cached_config
    )
    circuit_breaker = CircuitBreaker(
        connections.redis_client,
        [model.id for model in provider_catalog.enabled_models()],
        BreakerSettings(
            window_s=settings.breaker_window_s,
            min_requests=settings.breaker_min_requests,
            failure_ratio=settings.breaker_failure_ratio,
            open_s=settings.breaker_open_s,
        ),
    )
    usage_ledger = UsageLedger(connections.postgres_pool)
    usage_limiter = UsageLimiter(connections.redis_client, usage_ledger, settings.reservation_ttl_s)
    platform_spend_cap = PlatformSpendCap(connections.redis_client, settings.platform_daily_budget_inr)
    trace_publisher = TracePublisher(connections.redis_client)
    response_cache = ResponseCache(
        connections.postgres_pool,
        FastEmbedTextEmbedder(
            settings.embedding_model,
            settings.embedding_model_dir,
            settings.embedding_threads,
            settings.embedding_max_pending,
        ),
        settings.cache_cleanup_interval_s,
    )
    shadow_runner = ShadowRunner(
        connections.postgres_pool,
        provider_adapters,
        {model.id: model for model in provider_catalog.enabled_models()},
        platform_spend_cap,
        provider_catalog.usd_to_inr,
        settings.shadow_timeout_s,
        settings.shadow_max_in_flight,
    )
    app.state.gateway = GatewayState(
        provider_catalog=provider_catalog,
        team_lookup=team_lookup,
        route_planner=RoutePlanner(provider_catalog.enabled_models(), latency_tracker),
        fallback_executor=FallbackExecutor(
            provider_adapters,
            circuit_breaker,
            latency_tracker,
            settings.request_deadline_s,
            settings.stream_first_chunk_timeout_s,
        ),
        usage_accounting=UsageAccounting(
            usage_limiter,
            usage_ledger,
            platform_spend_cap,
            provider_catalog.usd_to_inr,
            settings.default_reserved_completion_tokens,
            settings.max_reserved_completion_tokens,
        ),
        trace_publisher=trace_publisher,
        response_cache=response_cache,
        prompt_registry=prompt_registry,
        cache_max_temperature=settings.cache_max_temperature,
        provider_adapters=provider_adapters,
        chaos_header_enabled=settings.chaos_header_enabled,
        shadow_runner=shadow_runner,
    )
    try:
        await config_watcher.start()
        await circuit_breaker.start()
        usage_ledger.start()
        trace_publisher.start()
        response_cache.start()
        yield
    finally:
        await shadow_runner.stop()
        await response_cache.stop()
        await usage_limiter.wait_for_settlements()
        await platform_spend_cap.wait_for_adds()
        await trace_publisher.stop()
        await usage_ledger.stop()
        await circuit_breaker.stop()
        await config_watcher.stop()
        for adapter in provider_adapters.values():
            await adapter.close()


def get_gateway_state(request: Request) -> GatewayState:
    gateway_state: GatewayState = request.app.state.gateway
    return gateway_state
