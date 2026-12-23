import asyncio
import logging
import random
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg

from gateway.guardrails.response_format import AnswerCheck, answer_errors
from gateway.limits.platform_spend_cap import PlatformSpendCap
from gateway.limits.token_usage import answer_characters_in_completion, usage_or_estimate
from gateway.providers.base import ChatBody, ProviderAdapter, ProviderError
from tomato_common.provider_catalog import ModelConfig

logger = logging.getLogger("shadow_runner")

SAVE_RESULT = """
INSERT INTO shadow_results (team_id, request_id, model_id, succeeded, http_status, latency_ms, prompt_tokens,
                            completion_tokens, cost_micro_inr, agreement, schema_ok)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
"""
WORD = re.compile(r"\w+")
# Request fields that only make sense for the caller's own stream.
STREAM_ONLY_FIELDS = ("stream", "stream_options")


@dataclass(frozen=True, slots=True)
class ShadowTest:
    model_id: str
    sample_percent: int


@dataclass(frozen=True, slots=True)
class MainAnswer:
    # What the caller already got, as the model saw it (PII still as placeholders).
    request_id: str
    model_id: str
    text: str | None
    # None when unknown: a relayed stream keeps the answer text but not its tool calls.
    tool_names: frozenset[str] | None


def first_message(completion: ChatBody) -> dict[str, Any]:
    message = ((completion.get("choices") or [{}])[0]).get("message")
    return message if isinstance(message, dict) else {}


def answer_text_in(completion: ChatBody) -> str | None:
    content = first_message(completion).get("content")
    return content if isinstance(content, str) else None


def tool_names_in(completion: ChatBody) -> frozenset[str]:
    tool_calls = first_message(completion).get("tool_calls") or []
    return frozenset(str((call.get("function") or {}).get("name")) for call in tool_calls)


def agreement_between(main: MainAnswer, shadow_text: str | None, shadow_tools: frozenset[str]) -> float | None:
    # Cheap on purpose: the embedding model is kept for the cache, which real requests wait on.
    if main.tool_names is None and shadow_tools:
        return None
    if main.tool_names or shadow_tools:
        return 1.0 if main.tool_names == shadow_tools else 0.0
    main_words, shadow_words = (
        set(WORD.findall((main.text or "").lower())),
        set(WORD.findall((shadow_text or "").lower())),
    )
    if not main_words or not shadow_words:
        return None
    return len(main_words & shadow_words) / len(main_words | shadow_words)


class ShadowRunner:
    # Sends a sample of answered requests to a second model after the caller has its answer, and keeps the numbers.
    # It never retries and never touches the breaker or latency ranking, so a bad shadow model can't hurt real traffic.
    def __init__(
        self,
        postgres_pool: asyncpg.Pool,
        provider_adapters: dict[str, ProviderAdapter],
        models: dict[str, ModelConfig],
        platform_spend_cap: PlatformSpendCap,
        usd_to_inr: float,
        timeout_s: float,
        max_in_flight: int,
    ) -> None:
        self._postgres_pool = postgres_pool
        self._provider_adapters = provider_adapters
        self._models = models
        self._platform_spend_cap = platform_spend_cap
        self._usd_to_inr = usd_to_inr
        self._timeout_s = timeout_s
        self._max_in_flight = max_in_flight
        self._running: set[asyncio.Task[None]] = set()

    def maybe_shadow(
        self,
        team_id: uuid.UUID,
        shadow_test: ShadowTest | None,
        chat_body: ChatBody,
        main_answer: MainAnswer,
        answer_check: AnswerCheck | None,
    ) -> None:
        if shadow_test is None or shadow_test.model_id == main_answer.model_id:
            return
        # Over the limit the sample is skipped, not queued: shadows must never pile up behind real work.
        if len(self._running) >= self._max_in_flight or random.uniform(0, 100) >= shadow_test.sample_percent:  # noqa: S311
            return
        model = self._models.get(shadow_test.model_id)
        adapter = self._provider_adapters.get(model.provider) if model else None
        if model is None or adapter is None:
            return
        if self._platform_spend_cap.reached_when_last_checked:
            return
        shadow_body = {name: value for name, value in chat_body.items() if name not in STREAM_ONLY_FIELDS}
        task = asyncio.create_task(self._shadow(team_id, adapter, model, shadow_body, main_answer, answer_check))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def stop(self) -> None:
        for task in self._running:
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)

    async def _shadow(
        self,
        team_id: uuid.UUID,
        adapter: ProviderAdapter,
        model: ModelConfig,
        chat_body: ChatBody,
        main_answer: MainAnswer,
        answer_check: AnswerCheck | None,
    ) -> None:
        started = time.perf_counter()
        completion: ChatBody | None = None
        http_status: int | None = 200
        try:
            completion = await adapter.complete(chat_body, model, self._timeout_s)
        except ProviderError as error:
            http_status = error.status_code
        latency_ms = (time.perf_counter() - started) * 1000
        prompt_tokens = completion_tokens = cost_micro_inr = 0
        agreement = schema_ok = None
        if completion is not None:
            usage = usage_or_estimate(completion.get("usage"), chat_body, answer_characters_in_completion(completion))
            prompt_tokens, completion_tokens = usage.prompt_tokens, usage.completion_tokens
            cost_micro_inr = model.cost_micro_inr(prompt_tokens, completion_tokens, self._usd_to_inr)
            self._platform_spend_cap.add_in_background(cost_micro_inr)
            agreement = agreement_between(main_answer, answer_text_in(completion), tool_names_in(completion))
            schema_ok = None if answer_check is None else not answer_errors(answer_check, completion)[1]
        try:
            await self._postgres_pool.execute(
                SAVE_RESULT,
                team_id,
                main_answer.request_id,
                model.id,
                completion is not None,
                http_status,
                round(latency_ms, 1),
                prompt_tokens,
                completion_tokens,
                cost_micro_inr,
                agreement,
                schema_ok,
            )
        except (OSError, asyncpg.PostgresError) as error:
            logger.warning("could not save shadow result: %r", error)
