import pytest

from gateway.routing.chaos import parse_chaos_header


@pytest.mark.parametrize(
    ("header_value", "expected_providers"),
    [
        (None, set()),
        ("", set()),
        ("fail-provider=groq", {"groq"}),
        ("fail-provider=groq,Gemini", {"groq", "gemini"}),
        ("FAIL-PROVIDER = openai ; fail-provider=groq", {"openai", "groq"}),
        ("something-else=groq", set()),
        ("fail-provider=", set()),
    ],
)
def test_parse_chaos_header(header_value: str | None, expected_providers: set[str]) -> None:
    assert parse_chaos_header(header_value) == expected_providers
