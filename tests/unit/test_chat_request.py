import orjson
import pytest

from gateway.api.chat_completions import parse_chat_request
from gateway.errors import GatewayError


@pytest.mark.parametrize("max_tokens", ["abc", -5, 0])
def test_bad_max_tokens_is_a_clear_400(max_tokens: object) -> None:
    body = {"model": "auto", "messages": [{"role": "user", "content": "hi"}], "max_tokens": max_tokens}
    with pytest.raises(GatewayError) as raised:
        parse_chat_request(orjson.dumps(body))
    assert raised.value.status_code == 400
    assert "max_tokens" in raised.value.message
