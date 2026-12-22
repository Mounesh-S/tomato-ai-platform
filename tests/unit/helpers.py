import uuid
from collections import deque

from gateway.providers.base import ChatBody, ChunkStream, ProviderError
from gateway.team_lookup import RoutePolicy, TeamContext
from tomato_common.provider_catalog import ModelConfig


def make_model(model_id: str, provider: str, usd_per_million: float = 1.0, quality_score: int = 50) -> ModelConfig:
    return ModelConfig(
        id=model_id,
        provider=provider,
        input_usd_per_million=usd_per_million,
        output_usd_per_million=usd_per_million,
        quality_score=quality_score,
    )


def make_route(
    strategy: str = "cheapest", candidate_models: tuple[str, ...] = (), max_retries: int = 1, timeout_s: float = 5.0
) -> RoutePolicy:
    return RoutePolicy(
        name="default",
        strategy=strategy,
        candidate_models=candidate_models,
        timeout_s=timeout_s,
        max_retries=max_retries,
    )


def make_team(rpm: int = 100, token_budget: int | None = None, budget_paise: int | None = None) -> TeamContext:
    return TeamContext(
        team_id=uuid.uuid4(),
        team_name="support",
        api_key_id=uuid.uuid4(),
        rpm=rpm,
        token_budget=token_budget,
        budget_paise=budget_paise,
        blocked_topics=(),
        routes={},
    )


def completion_from(model: ModelConfig) -> ChatBody:
    return {"model": model.id, "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}]}


class ScriptedProvider:
    # Fails with the queued errors in order, then succeeds; records which models were called.
    def __init__(self, name: str, errors: list[ProviderError | None] | None = None) -> None:
        self.name = name
        self._queued_errors: deque[ProviderError | None] = deque(errors or [])
        self.called_models: list[str] = []

    def _next_error(self) -> ProviderError | None:
        return self._queued_errors.popleft() if self._queued_errors else None

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody:
        self.called_models.append(model.id)
        error = self._next_error()
        if error is not None:
            raise error
        return completion_from(model)

    async def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream:
        self.called_models.append(model.id)
        error = self._next_error()
        if error is not None:
            raise error
        yield {"model": model.id, "choices": [{"index": 0, "delta": {"content": "ok"}}]}

    async def close(self) -> None:
        return None


def provider_error(provider_name: str, status_code: int | None) -> ProviderError:
    return ProviderError(provider_name, f"status {status_code}", status_code)
