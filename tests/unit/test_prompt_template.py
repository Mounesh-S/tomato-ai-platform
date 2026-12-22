import pytest

from gateway.errors import GatewayError
from gateway.prompts.prompt_template import render_messages

TEMPLATE = (
    {"role": "system", "content": "You resolve refunds for {{ shop }}. Policy: {{policy}}"},
    {"role": "user", "content": "Order: {{order}}"},
)


def test_variables_are_filled_in() -> None:
    messages = render_messages("refunds", TEMPLATE, {"shop": "Tomato", "policy": "30 days", "order": {"id": "A17"}})
    assert messages[0]["content"] == "You resolve refunds for Tomato. Policy: 30 days"
    assert messages[1] == {"role": "user", "content": 'Order: {"id":"A17"}'}


def test_missing_variables_are_a_clear_400() -> None:
    with pytest.raises(GatewayError) as raised:
        render_messages("refunds", TEMPLATE, {"shop": "Tomato"})
    assert raised.value.status_code == 400
    assert "order, policy" in raised.value.message
