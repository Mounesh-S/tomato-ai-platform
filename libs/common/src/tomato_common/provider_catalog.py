import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, Field, model_validator

from tomato_common.settings import get_settings


class ProviderKind(StrEnum):
    OPENAI_COMPATIBLE = "openai_compatible"
    MOCK = "mock"


class ProviderConfig(BaseModel):
    name: str
    kind: ProviderKind
    base_url: str = ""
    api_key_env: str = ""
    # Request fields this provider rejects; removed before sending.
    unsupported_params: tuple[str, ...] = ()
    # Some providers refuse response_format together with tools; the gateway then checks the answer itself.
    json_format_with_tools: bool = True
    # Error codes that mean the model's answer was bad (not the request), so the next model gets a turn.
    model_failure_codes: tuple[str, ...] = ()
    # Gemini wants a thought_signature on every earlier tool call; calls made by other models get this stand-in.
    thought_signature_placeholder: str | None = None

    @property
    def api_key(self) -> str:
        return os.environ.get(self.api_key_env, "") if self.api_key_env else ""

    @property
    def is_mock(self) -> bool:
        return self.kind is ProviderKind.MOCK


class ModelConfig(BaseModel):
    id: str
    provider: str
    upstream_id: str = ""
    input_usd_per_million: float = Field(ge=0)
    output_usd_per_million: float = Field(ge=0)
    quality_score: int = Field(ge=1, le=100)
    # Values this model spells differently, e.g. {reasoning_effort: {none: low}}.
    param_values: dict[str, dict[str, str]] = {}

    @property
    def upstream_model_id(self) -> str:
        return self.upstream_id or self.id

    def cost_micro_inr(self, prompt_tokens: int, completion_tokens: int, usd_to_inr: float) -> int:
        # Price is per million tokens, so tokens * price * rate is already in millionths of a rupee.
        cost = (
            prompt_tokens * self.input_usd_per_million + completion_tokens * self.output_usd_per_million
        ) * usd_to_inr
        return round(cost)

    @property
    def blended_usd_per_million(self) -> float:
        # Chat traffic is input-heavy; a 3:1 input:output blend is the usual way to rank by price.
        return (3 * self.input_usd_per_million + self.output_usd_per_million) / 4


class ProviderCatalog(BaseModel):
    usd_to_inr: float = Field(gt=0)
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelConfig]

    @model_validator(mode="after")
    def models_use_known_providers(self) -> Self:
        unknown_providers = {model.provider for model in self.models.values()} - self.providers.keys()
        if unknown_providers:
            raise ValueError(f"models use unknown providers: {sorted(unknown_providers)}")
        return self

    def enabled_provider_names(self) -> list[str]:
        # Mocks serve only when no real provider has a key, so a forgotten mock flag never takes real traffic.
        real_providers = [name for name, config in self.providers.items() if not config.is_mock and config.api_key]
        if real_providers or not get_settings().mock_providers_enabled:
            return real_providers
        return [name for name, config in self.providers.items() if config.is_mock]

    def enabled_models(self) -> list[ModelConfig]:
        enabled_providers = set(self.enabled_provider_names())
        return [model for model in self.models.values() if model.provider in enabled_providers]


def read_provider_catalog(path: Path) -> ProviderCatalog:
    raw_config = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ProviderCatalog(
        usd_to_inr=raw_config["usd_to_inr"],
        providers={name: ProviderConfig(name=name, **config) for name, config in raw_config["providers"].items()},
        models={model["id"]: ModelConfig(**model) for model in raw_config["models"]},
    )


@lru_cache
def get_provider_catalog() -> ProviderCatalog:
    return read_provider_catalog(get_settings().providers_file)
