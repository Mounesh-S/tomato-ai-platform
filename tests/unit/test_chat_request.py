import orjson
import pytest

from gateway.chat_request import parse_chat_request
from gateway.errors import GatewayError


@pytest.mark.parametrize("max_tokens", ["abc", -5, 0])
def test_bad_max_tokens_is_a_clear_400(max_tokens: object) -> None:
    body = {"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": max_tokens}
    with pytest.raises(GatewayError) as raised:
        parse_chat_request(orjson.dumps(body))
    assert raised.value.status_code == 400
    assert "max_tokens" in raised.value.message


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"n": 0}, "n"),
        ({"n": 500}, "n"),
        ({"tools": "x"}, "tools"),
        ({"temperature": "hot"}, "temperature"),
        ({"user": 5}, "user"),
        ({"response_format": "json"}, "response_format"),
        ({"messages": [1]}, "messages"),
    ],
)
def test_wrong_types_in_fields_the_gateway_reads_are_a_clear_400(body: dict[str, object], field: str) -> None:
    with pytest.raises(GatewayError) as raised:
        parse_chat_request(orjson.dumps({"model": "auto", **body}))
    assert raised.value.status_code == 400
    assert raised.value.message.startswith(field)


@pytest.mark.parametrize("raw_body", [b"[1]", b"not json", b'"text"'])
def test_a_body_that_is_not_a_json_object_is_a_400(raw_body: bytes) -> None:
    with pytest.raises(GatewayError) as raised:
        parse_chat_request(raw_body)
    assert raised.value.status_code == 400


def test_numbers_too_big_for_64_bits_cannot_break_later_encoding() -> None:
    request = parse_chat_request(b'{"model": "auto", "seed": 1000000000000000000000000000000}')

    orjson.dumps(request.model_dump(exclude_unset=True))


def test_unset_fields_are_not_added_to_what_the_provider_gets() -> None:
    request = parse_chat_request(b'{"model": "auto", "messages": []}')

    assert request.model_dump(exclude_unset=True) == {"model": "auto", "messages": []}
