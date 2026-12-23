import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from gateway.guardrails.response_format import JsonSchemaCheck
from gateway.limits.platform_spend_cap import PlatformSpendCap
from gateway.providers.base import ChatBody, ProviderError
from gateway.routing.shadow_runner import MainAnswer, ShadowRunner, ShadowTest, agreement_between
from tests.unit.helpers import ScriptedProvider, make_model

SHADOW_MODEL = make_model("shadow-model", "shadow-provider")
QUESTION: ChatBody = {
    "model": "auto",
    "stream": True,
    "stream_options": {"include_usage": True},
    "messages": [{"role": "user", "content": "hi [PHONE_1]"}],
}


def main_answer(text: str | None = "ok", tool_names: frozenset[str] | None = frozenset()) -> MainAnswer:
    return MainAnswer(request_id="req-1", model_id="main-model", text=text, tool_names=tool_names)


def runner_with(provider: ScriptedProvider, max_in_flight: int = 4) -> tuple[ShadowRunner, AsyncMock]:
    postgres_pool = AsyncMock()
    models = {SHADOW_MODEL.id: SHADOW_MODEL}
    spend_cap = PlatformSpendCap(AsyncMock(), daily_budget_inr=0)
    runner = ShadowRunner(postgres_pool, {provider.name: provider}, models, spend_cap, 90.0, 5.0, max_in_flight)
    return runner, postgres_pool


async def finished(runner: ShadowRunner) -> None:
    await asyncio.gather(*list(runner._running))


async def test_a_sampled_request_is_answered_again_and_only_numbers_are_saved() -> None:
    provider = ScriptedProvider("shadow-provider")
    runner, postgres_pool = runner_with(provider)

    runner.maybe_shadow(uuid.uuid4(), ShadowTest(SHADOW_MODEL.id, 100), QUESTION, main_answer(), None)
    await finished(runner)

    assert provider.called_models == ["shadow-model"]
    saved = postgres_pool.execute.call_args.args
    assert saved[2:6] == ("req-1", "shadow-model", True, 200)
    assert saved[10] == 1.0  # both answered "ok"
    assert "ok" not in saved


async def test_the_shadow_gets_a_plain_request_with_the_masked_messages() -> None:
    seen_bodies: list[ChatBody] = []
    provider = ScriptedProvider("shadow-provider")
    original_complete = provider.complete

    async def remember_body(chat_body: ChatBody, model: object, timeout_s: float) -> ChatBody:
        seen_bodies.append(chat_body)
        return await original_complete(chat_body, SHADOW_MODEL, timeout_s)

    provider.complete = remember_body  # type: ignore[method-assign]
    runner, _ = runner_with(provider)
    runner.maybe_shadow(uuid.uuid4(), ShadowTest(SHADOW_MODEL.id, 100), QUESTION, main_answer(), None)
    await finished(runner)

    assert seen_bodies == [{"model": "auto", "messages": [{"role": "user", "content": "hi [PHONE_1]"}]}]


async def test_a_failing_shadow_is_recorded_without_retrying() -> None:
    provider = ScriptedProvider("shadow-provider", [ProviderError("shadow-provider", "rate limited", 429)])
    runner, postgres_pool = runner_with(provider)

    runner.maybe_shadow(uuid.uuid4(), ShadowTest(SHADOW_MODEL.id, 100), QUESTION, main_answer(), None)
    await finished(runner)

    assert provider.called_models == ["shadow-model"]
    assert postgres_pool.execute.call_args.args[4:6] == (False, 429)


@pytest.mark.parametrize(
    ("shadow_test", "main_model"),
    [
        (None, "main-model"),
        (ShadowTest("shadow-model", 100), "shadow-model"),
        (ShadowTest("missing", 100), "main-model"),
    ],
)
async def test_nothing_is_shadowed_without_a_test_for_the_same_model_or_an_unknown_one(
    shadow_test: ShadowTest | None, main_model: str
) -> None:
    provider = ScriptedProvider("shadow-provider")
    runner, _ = runner_with(provider)
    answer = MainAnswer(request_id="req-1", model_id=main_model, text="ok", tool_names=frozenset())

    runner.maybe_shadow(uuid.uuid4(), shadow_test, QUESTION, answer, None)
    await finished(runner)

    assert provider.called_models == []


async def test_beyond_the_in_flight_limit_samples_are_skipped_not_queued() -> None:
    provider = ScriptedProvider("shadow-provider")
    runner, _ = runner_with(provider, max_in_flight=2)

    for _ in range(5):
        runner.maybe_shadow(uuid.uuid4(), ShadowTest(SHADOW_MODEL.id, 100), QUESTION, main_answer(), None)
    await finished(runner)

    assert len(provider.called_models) == 2


async def test_the_shadow_answer_is_checked_against_the_callers_schema() -> None:
    runner, postgres_pool = runner_with(ScriptedProvider("shadow-provider"))
    schema_check = JsonSchemaCheck({"type": "object"})

    runner.maybe_shadow(uuid.uuid4(), ShadowTest(SHADOW_MODEL.id, 100), QUESTION, main_answer(), schema_check)
    await finished(runner)

    assert postgres_pool.execute.call_args.args[11] is False  # "ok" is not a JSON object


def test_agreement_compares_tools_first_then_words() -> None:
    assert agreement_between(main_answer(tool_names=frozenset({"refund"})), None, frozenset({"refund"})) == 1.0
    assert agreement_between(main_answer(tool_names=frozenset({"refund"})), "no", frozenset()) == 0.0
    assert agreement_between(main_answer(tool_names=None), None, frozenset({"refund"})) is None
    assert agreement_between(main_answer("the order is late"), "your order is late", frozenset()) == pytest.approx(0.6)
    assert agreement_between(main_answer(""), "anything", frozenset()) is None
