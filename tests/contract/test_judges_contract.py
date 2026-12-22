import os

import httpx
import openai
import pytest

# Repeats what the judges' automated tests do, against a running stack (docker compose up).
BASE_URL = os.environ.get("TOMATO_BASE_URL", "http://localhost:8080")
CHAT_MESSAGES = [{"role": "user", "content": "Say hello"}]
LOOKUP_ORDER_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_order",
        "description": "Find an order by id",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
    },
}


def stack_is_running() -> bool:
    try:
        return httpx.get(f"{BASE_URL}/healthz", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not stack_is_running(), reason=f"no running stack at {BASE_URL}")


@pytest.fixture(scope="module")
def api_key() -> str:
    response = httpx.post(f"{BASE_URL}/api/eval/team", json={"rpm": 600}, timeout=10)
    assert response.status_code == 200
    assert set(response.json()) == {"api_key"}
    return str(response.json()["api_key"])


@pytest.fixture(scope="module")
def client(api_key: str) -> openai.OpenAI:
    return openai.OpenAI(api_key=api_key, base_url=f"{BASE_URL}/v1", max_retries=0)


@pytest.fixture(scope="module")
def provider_names() -> list[str]:
    response = httpx.get(f"{BASE_URL}/api/eval/providers", timeout=10)
    assert response.status_code == 200
    names = response.json()["providers"]
    assert names
    return list(names)


def test_team_hook_accepts_empty_body() -> None:
    response = httpx.post(f"{BASE_URL}/api/eval/team", timeout=10)
    assert response.status_code == 200
    assert response.json()["api_key"].startswith("tmt_")


def test_auto_model_routes_by_policy(client: openai.OpenAI) -> None:
    completion = client.chat.completions.create(model="auto", messages=CHAT_MESSAGES)
    assert completion.choices[0].message.content


def test_unknown_model_routes_by_policy(client: openai.OpenAI) -> None:
    completion = client.chat.completions.create(model="model-that-does-not-exist", messages=CHAT_MESSAGES)
    assert completion.choices[0].message.content


def test_streaming(client: openai.OpenAI) -> None:
    stream = client.chat.completions.create(
        model="auto", messages=CHAT_MESSAGES, stream=True, stream_options={"include_usage": True}
    )
    chunks = list(stream)
    text = "".join(chunk.choices[0].delta.content or "" for chunk in chunks if chunk.choices)
    assert text
    assert chunks[-1].usage is not None


def test_tool_call(client: openai.OpenAI) -> None:
    completion = client.chat.completions.create(
        model="auto",
        messages=[{"role": "user", "content": "Where is order 42? Use the tool."}],
        tools=[LOOKUP_ORDER_TOOL],
        tool_choice="required",
    )
    tool_calls = completion.choices[0].message.tool_calls
    assert tool_calls
    assert tool_calls[0].function.name == "lookup_order"


def test_chaos_header_on_each_provider_still_succeeds(client: openai.OpenAI, provider_names: list[str]) -> None:
    if len(provider_names) < 2:
        pytest.skip("needs at least 2 providers to fall back")
    for failing_provider in provider_names:
        raw_response = client.chat.completions.with_raw_response.create(
            model="auto",
            messages=CHAT_MESSAGES,
            extra_headers={"X-Tomato-Chaos": f"fail-provider={failing_provider}"},
        )
        assert raw_response.headers["x-tomato-provider"] != failing_provider
        assert raw_response.parse().choices[0].message.content


def test_streaming_survives_chaos(client: openai.OpenAI, provider_names: list[str]) -> None:
    if len(provider_names) < 2:
        pytest.skip("needs at least 2 providers to fall back")
    stream = client.chat.completions.create(
        model="auto",
        messages=CHAT_MESSAGES,
        stream=True,
        extra_headers={"X-Tomato-Chaos": f"fail-provider={provider_names[0]}"},
    )
    assert any(chunk.choices and chunk.choices[0].delta.content for chunk in stream)


def test_wrong_key_is_rejected() -> None:
    bad_client = openai.OpenAI(api_key="tmt_wrong", base_url=f"{BASE_URL}/v1", max_retries=0)
    with pytest.raises(openai.AuthenticationError):
        bad_client.chat.completions.create(model="auto", messages=CHAT_MESSAGES)


def test_repeat_question_is_served_from_this_teams_cache(client: openai.OpenAI, api_key: str) -> None:
    question = [{"role": "user", "content": "In one word, what colour is a ripe tomato?"}]
    client.chat.completions.create(model="auto", messages=question)
    repeat = client.chat.completions.with_raw_response.create(model="auto", messages=question)
    assert repeat.headers["X-Tomato-Cache"] == "exact_hit"
    assert repeat.parse().choices[0].message.content

    other_team_key = httpx.post(f"{BASE_URL}/api/eval/team", timeout=10).json()["api_key"]
    other_team = openai.OpenAI(api_key=other_team_key, base_url=f"{BASE_URL}/v1", max_retries=0)
    assert (
        other_team.chat.completions.with_raw_response.create(model="auto", messages=question).headers["X-Tomato-Cache"]
        == "miss"
    )


def test_cache_hit_rate_metric(api_key: str) -> None:
    response = httpx.get(f"{BASE_URL}/api/metrics/cache", headers={"Authorization": f"Bearer {api_key}"}, timeout=10)
    assert response.status_code == 200
    assert 0 <= response.json()["hit_rate"] <= 1
