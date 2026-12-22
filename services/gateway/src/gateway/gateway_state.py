from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, Request

from gateway.model_selection import ModelSelector
from gateway.providers.base import ProviderAdapter
from gateway.providers.registry import build_provider_adapters
from gateway.team_lookup import TeamLookup
from tomato_common.connections import Connections
from tomato_common.provider_catalog import ProviderCatalog, get_provider_catalog
from tomato_common.settings import get_settings


@dataclass(frozen=True, slots=True)
class GatewayState:
    provider_catalog: ProviderCatalog
    team_lookup: TeamLookup
    model_selector: ModelSelector
    provider_adapters: dict[str, ProviderAdapter]


@asynccontextmanager
async def set_up_gateway(app: FastAPI, connections: Connections) -> AsyncIterator[None]:
    settings = get_settings()
    provider_catalog = get_provider_catalog()
    provider_adapters = build_provider_adapters(provider_catalog, settings)
    app.state.gateway = GatewayState(
        provider_catalog=provider_catalog,
        team_lookup=TeamLookup(connections.postgres_pool, settings.default_rpm),
        model_selector=ModelSelector(provider_catalog),
        provider_adapters=provider_adapters,
    )
    try:
        yield
    finally:
        for adapter in provider_adapters.values():
            await adapter.close()


def get_gateway_state(request: Request) -> GatewayState:
    gateway_state: GatewayState = request.app.state.gateway
    return gateway_state
