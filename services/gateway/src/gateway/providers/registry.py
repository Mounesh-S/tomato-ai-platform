from collections.abc import Callable

from gateway.providers.base import ProviderAdapter
from gateway.providers.mock import MockProvider
from gateway.providers.openai_compatible import OpenAICompatibleProvider
from tomato_common.provider_catalog import ProviderCatalog, ProviderConfig, ProviderKind
from tomato_common.settings import Settings

# A new kind of provider = one new adapter class + one line here.
ADAPTER_BUILDERS: dict[ProviderKind, Callable[[ProviderConfig, Settings], ProviderAdapter]] = {
    ProviderKind.OPENAI_COMPATIBLE: lambda config, settings: OpenAICompatibleProvider(
        config, settings.provider_connect_timeout_s, settings.provider_max_connections
    ),
    ProviderKind.MOCK: lambda config, settings: MockProvider(config.name, settings.mock_latency_ms),
}


def build_provider_adapters(catalog: ProviderCatalog, settings: Settings) -> dict[str, ProviderAdapter]:
    adapters: dict[str, ProviderAdapter] = {}
    for provider_name in catalog.enabled_provider_names():
        provider_config = catalog.providers[provider_name]
        build_adapter = ADAPTER_BUILDERS.get(provider_config.kind)
        if build_adapter is None:
            raise ValueError(f"No adapter for provider kind '{provider_config.kind}' (provider '{provider_name}')")
        adapters[provider_name] = build_adapter(provider_config, settings)
    return adapters
