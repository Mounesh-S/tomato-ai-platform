import time

import pytest

from gateway.caching.cache_key import cache_key_for, is_cacheable, literal_tokens
from tests.unit.helpers import make_route

ROUTE = make_route()


def ask(question: str, **settings: object) -> dict[str, object]:
    return {"messages": [{"role": "system", "content": "Be brief"}, {"role": "user", "content": question}], **settings}


def test_same_request_gets_same_exact_key_whatever_the_stream_flag() -> None:
    plain = cache_key_for(ask("How do I get a refund?"), ROUTE, "auto")
    streamed = cache_key_for(ask("How do I get a refund?", stream=True), ROUTE, "auto")
    assert plain.exact_hash == streamed.exact_hash


def test_reworded_question_shares_scope_but_not_exact_key() -> None:
    first = cache_key_for(ask("How do I get a refund?"), ROUTE, "auto")
    reworded = cache_key_for(ask("how can I get my refund"), ROUTE, "auto")
    assert first.scope_hash == reworded.scope_hash
    assert first.exact_hash != reworded.exact_hash
    assert reworded.question == "how can I get my refund"


@pytest.mark.parametrize(
    ("first", "second"),
    [("What is 2+2?", "What is 2+3?"), ("Status of order A17", "Status of order B42"), ("Refund ₹500", "Refund ₹5000")],
)
def test_different_numbers_or_ids_never_share_an_answer(first: str, second: str) -> None:
    assert cache_key_for(ask(first), ROUTE, "auto").scope_hash != cache_key_for(ask(second), ROUTE, "auto").scope_hash


def test_settings_model_and_route_change_the_scope() -> None:
    base = cache_key_for(ask("hi"), ROUTE, "auto").scope_hash
    assert cache_key_for(ask("hi", temperature=0.2), ROUTE, "auto").scope_hash != base
    assert cache_key_for(ask("hi"), ROUTE, "gemini-helium").scope_hash != base
    assert cache_key_for(ask("hi"), make_route(strategy="fastest"), "auto").scope_hash != base


def test_literal_tokens_ignore_spacing_and_case() -> None:
    assert literal_tokens("Is 2 + 2 four, order a17?") == ["2+2", "a17"]


@pytest.mark.parametrize(
    "chat_body",
    [
        ask("hi", tools=[{"type": "function", "function": {"name": "f"}}]),
        ask("hi", temperature=1.2),
        ask("hi", n=2),
        {"messages": [{"role": "tool", "tool_call_id": "c1", "content": "42"}]},
    ],
)
def test_tools_randomness_and_many_answers_are_not_cached(chat_body: dict[str, object]) -> None:
    assert not is_cacheable(chat_body, max_temperature=0.7)


def test_plain_question_is_cacheable() -> None:
    assert is_cacheable(ask("hi", temperature=0.2), max_temperature=0.7)


LONG_RUNS = ["a" * 200_000, "x@" * 100_000, "a1 " * 70_000]


@pytest.mark.parametrize("text", LONG_RUNS, ids=["letters", "at-signs", "short-ids"])
def test_literal_tokens_stays_fast_on_long_runs(text: str) -> None:
    started_at = time.perf_counter()
    literal_tokens(text)
    assert time.perf_counter() - started_at < 0.5
