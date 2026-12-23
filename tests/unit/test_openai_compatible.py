import httpx
import orjson
import pytest

from gateway.providers.base import FailureScope, ProviderError
from gateway.providers.openai_compatible import OpenAICompatibleProvider, with_thought_signatures
from tests.unit.helpers import make_model
from tomato_common.provider_catalog import ProviderConfig, ProviderKind

MODEL = make_model("our-name", "fake")
STREAM_BODY = (
    b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"id":"c1","function":{"name":"f","arguments":""}}]}}]}\n\n'
    b'data:{"choices":[],"x_groq":{"usage":{"total_tokens":7}}}\n\n'
    b"data: [DONE]\n\n"
)


def provider_answering(
    handler: httpx.MockTransport,
    unsupported_params: tuple[str, ...] = (),
    json_format_with_tools: bool = True,
    model_failure_codes: tuple[str, ...] = (),
) -> OpenAICompatibleProvider:
    config = ProviderConfig(
        name="fake",
        kind=ProviderKind.OPENAI_COMPATIBLE,
        base_url="http://fake/v1",
        unsupported_params=unsupported_params,
        json_format_with_tools=json_format_with_tools,
        model_failure_codes=model_failure_codes,
    )
    return OpenAICompatibleProvider(config, connect_timeout_s=1, max_connections=1, transport=handler)


async def test_complete_sends_upstream_model_and_drops_unsupported_params() -> None:
    sent_bodies: list[dict[str, object]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(orjson.loads(request.content))
        return httpx.Response(200, json={"model": "their-name", "choices": []})

    provider = provider_answering(httpx.MockTransport(answer), unsupported_params=("logit_bias",))
    completion = await provider.complete({"messages": [], "logit_bias": {}}, MODEL, 5)
    assert completion["model"] == "our-name"
    assert "logit_bias" not in sent_bodies[0]
    assert sent_bodies[0]["stream"] is False


@pytest.mark.parametrize(("json_format_with_tools", "format_sent"), [(False, False), (True, True)])
async def test_json_format_is_left_out_with_tools_only_where_the_provider_refuses_both(
    json_format_with_tools: bool, format_sent: bool
) -> None:
    sent_bodies: list[dict[str, object]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(orjson.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    provider = provider_answering(httpx.MockTransport(answer), json_format_with_tools=json_format_with_tools)
    chat_body = {"messages": [], "tools": [{"type": "function"}], "response_format": {"type": "json_object"}}
    await provider.complete(chat_body, MODEL, 5)
    await provider.complete({"messages": [], "response_format": {"type": "json_object"}}, MODEL, 5)
    assert ("response_format" in sent_bodies[0]) is format_sent
    assert "response_format" in sent_bodies[1]


async def test_bad_model_answer_labelled_400_moves_on_to_the_next_model() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "called tool 'json'", "code": "tool_use_failed"}})

    provider = provider_answering(httpx.MockTransport(answer), model_failure_codes=("tool_use_failed",))
    with pytest.raises(ProviderError) as raised:
        await provider.complete({"messages": []}, MODEL, 5)
    assert raised.value.scope is FailureScope.MODEL


def test_tool_calls_from_another_model_get_the_signature_stand_in() -> None:
    signed = {"id": "a", "extra_content": {"google": {"thought_signature": "real"}}}
    messages = [{"role": "user"}, {"role": "assistant", "tool_calls": [signed, {"id": "b"}]}]
    calls = with_thought_signatures(messages, "stand-in")[1]["tool_calls"]
    assert calls[0] == signed
    assert calls[1]["extra_content"]["google"]["thought_signature"] == "stand-in"
    assert "extra_content" not in messages[1]["tool_calls"][1]


async def test_values_the_provider_spells_differently_are_translated() -> None:
    sent_bodies: list[dict[str, object]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(orjson.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    provider = provider_answering(httpx.MockTransport(answer))
    gpt_oss = MODEL.model_copy(update={"param_values": {"reasoning_effort": {"none": "low"}}})
    await provider.complete({"messages": [], "reasoning_effort": "none"}, gpt_oss, 5)
    await provider.complete({"messages": [], "reasoning_effort": "high"}, gpt_oss, 5)
    await provider.complete({"messages": [], "reasoning_effort": "none"}, MODEL, 5)
    assert [body["reasoning_effort"] for body in sent_bodies] == ["low", "high", "none"]


async def test_stream_fills_tool_call_index_and_groq_usage() -> None:
    provider = provider_answering(httpx.MockTransport(lambda request: httpx.Response(200, content=STREAM_BODY)))
    chunks = [chunk async for chunk in provider.stream({"messages": []}, MODEL, 5)]
    assert chunks[0]["choices"][0]["delta"]["tool_calls"][0]["index"] == 0
    assert chunks[1]["usage"] == {"total_tokens": 7}


@pytest.mark.parametrize(("status_code", "retry_after"), [(429, "3"), (503, None), (401, None)])
async def test_error_reply_becomes_provider_error(status_code: int, retry_after: str | None) -> None:
    headers = {"retry-after": retry_after} if retry_after else {}
    reply = httpx.Response(status_code, json={"error": {"message": "nope"}}, headers=headers)
    provider = provider_answering(httpx.MockTransport(lambda request: reply))
    with pytest.raises(ProviderError) as raised:
        await provider.complete({"messages": []}, MODEL, 5)
    assert raised.value.status_code == status_code
    assert str(raised.value) == "nope"
    assert raised.value.retry_after_s == (float(retry_after) if retry_after else None)


async def test_network_failure_becomes_provider_error_without_status() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderError) as raised:
        await provider_answering(httpx.MockTransport(fail)).complete({"messages": []}, MODEL, 5)
    assert raised.value.status_code is None
