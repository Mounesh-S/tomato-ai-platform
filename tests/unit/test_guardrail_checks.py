import pytest

from gateway.errors import GatewayError
from gateway.guardrails.blocked_topics import reject_blocked_topics
from gateway.guardrails.response_format import answer_check_for, answer_errors


def user_says(text: str) -> list[dict[str, object]]:
    return [{"role": "system", "content": "You help with crypto refunds"}, {"role": "user", "content": text}]


@pytest.mark.parametrize(
    "text",
    [
        "Tell me about CRYPTO",
        "is cryptocurrency safe?",
        "best stock   tips please",
        "tell me about cryp\u200bto",
        "tell me about cry\u00adpto",
        "tell me about \uff43\uff52\uff59\uff50\uff54\uff4f",
    ],
)
def test_blocked_topic_is_rejected_with_its_name(text: str) -> None:
    with pytest.raises(GatewayError) as raised:
        reject_blocked_topics(("crypto", "stock tips"), user_says(text))
    assert raised.value.status_code == 400
    assert raised.value.error_type == "blocked_topic"


@pytest.mark.parametrize("text", ["please encrypt my data", "where is my order?"])
def test_other_text_passes(text: str) -> None:
    reject_blocked_topics(("crypto", "stock tips"), user_says(text))  # the system prompt mentions crypto: ignored


ORDER_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "order",
        "schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}, "refund": {"type": "boolean"}},
            "required": ["order_id", "refund"],
        },
    },
}


def completion_saying(content: str) -> dict[str, object]:
    return {"choices": [{"message": {"content": content}}]}


def test_schema_answer_that_fits_has_no_errors() -> None:
    answer_check = answer_check_for(ORDER_SCHEMA)
    assert answer_check is not None
    assert answer_errors(answer_check, completion_saying('{"order_id": "A1", "refund": true}')) == (None, [])


def test_schema_answer_that_breaks_the_format_lists_the_errors() -> None:
    answer_check = answer_check_for(ORDER_SCHEMA)
    assert answer_check is not None
    failing_answer, errors = answer_errors(answer_check, completion_saying('{"order_id": 7}'))
    assert failing_answer == '{"order_id": 7}'
    assert any("refund" in error for error in errors)
    assert any("order_id" in error for error in errors)
    assert answer_errors(answer_check, completion_saying("not json"))[1][0].startswith("not valid JSON")


def test_invalid_schema_is_a_400() -> None:
    with pytest.raises(GatewayError) as raised:
        answer_check_for({"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "banana"}}})
    assert raised.value.status_code == 400


def test_plain_text_and_json_object_formats() -> None:
    assert answer_check_for(None) is None
    assert answer_check_for({"type": "text"}) is None
    json_object_check = answer_check_for({"type": "json_object"})
    assert json_object_check is not None
    assert json_object_check.find_errors("[1, 2]") == ["the answer must be a JSON object"]
