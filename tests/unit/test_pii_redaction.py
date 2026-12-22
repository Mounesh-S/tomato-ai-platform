import pytest

from gateway.guardrails.pii_redaction import PiiRedaction


@pytest.mark.parametrize(
    ("text", "placeholder"),
    [
        ("call 9876543210 now", "[PHONE_1]"),
        ("call +91 98765 43210 now", "[PHONE_1]"),
        ("call 098765-43210 now", "[PHONE_1]"),
        ("mail asha.k+orders@tomato.co.in today", "[EMAIL_1]"),
        ("aadhaar 2345 6789 0123 ok", "[AADHAAR_1]"),
        ("aadhaar 234567890123 ok", "[AADHAAR_1]"),
        ("pan ABCPE1234F ok", "[PAN_1]"),
        ("pan abcpe1234f ok", "[PAN_1]"),
        ("pan ABCDE1234F ok", "[PAN_1]"),
    ],
)
def test_each_kind_of_personal_data_is_hidden(text: str, placeholder: str) -> None:
    redacted = PiiRedaction().redact_text(text)
    assert placeholder in redacted
    assert not any(character.isdigit() for character in redacted.replace(placeholder, ""))


@pytest.mark.parametrize(
    "text", ["order 12345 costs ₹1500", "on 2026-12-22 at 10:30", "ticket 1234567890", "pincode 560001"]
)
def test_ordinary_numbers_are_left_alone(text: str) -> None:
    assert PiiRedaction().redact_text(text) == text


def test_same_value_gets_the_same_placeholder_and_comes_back() -> None:
    redaction = PiiRedaction()
    redacted = redaction.redact_text("9876543210, again 9876543210, other 9123456780")
    assert redacted == "[PHONE_1], again [PHONE_1], other [PHONE_2]"
    assert redaction.redacted_count == 2
    assert redaction.restore_text("I will call [PHONE_2]") == "I will call 9123456780"


def test_messages_and_tool_calls_are_redacted_and_answers_restored() -> None:
    redaction = PiiRedaction()
    messages = redaction.redact_messages(
        [
            {"role": "user", "content": [{"type": "text", "text": "refund to me@x.com"}]},
            {
                "role": "assistant",
                "tool_calls": [{"id": "c1", "function": {"name": "lookup", "arguments": '{"phone":"9876543210"}'}}],
            },
        ]
    )
    assert messages[0]["content"][0]["text"] == "refund to [EMAIL_1]"
    assert messages[1]["tool_calls"][0]["function"]["arguments"] == '{"phone":"[PHONE_1]"}'

    completion = {
        "choices": [
            {
                "message": {
                    "content": "Done for [EMAIL_1]",
                    "tool_calls": [{"function": {"arguments": '{"phone":"[PHONE_1]"}'}}],
                }
            }
        ]
    }
    redaction.restore_completion(completion)
    message = completion["choices"][0]["message"]
    assert message["content"] == "Done for me@x.com"
    assert message["tool_calls"][0]["function"]["arguments"] == '{"phone":"9876543210"}'


def content_chunk(text: str, finish_reason: str | None = None) -> dict[str, object]:
    return {"id": "c", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish_reason}]}


def test_placeholder_split_across_stream_chunks_is_restored() -> None:
    redaction = PiiRedaction()
    redaction.redact_text("9876543210")
    restorer = redaction.stream_restorer()
    assert restorer is not None
    pieces = ["Calling [PHO", "NE_", "1] now", " [lowercase] [EMA"]
    streamed = [restorer.rewrite(content_chunk(piece))["choices"][0]["delta"]["content"] for piece in pieces]
    final = restorer.rewrite(content_chunk("", finish_reason="stop"))["choices"][0]["delta"]["content"]
    assert streamed == ["Calling ", "", "9876543210 now", " [lowercase] "]
    assert final == "[EMA"  # held until the stream finished, then sent as is


def test_split_tool_call_arguments_are_restored() -> None:
    redaction = PiiRedaction()
    redaction.redact_text("me@x.com")
    restorer = redaction.stream_restorer()
    assert restorer is not None

    def tool_chunk(arguments: str) -> dict[str, object]:
        return {
            "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": arguments}}]}}]
        }

    first = restorer.rewrite(tool_chunk('{"email":"[EMA'))
    second = restorer.rewrite(tool_chunk('IL_1]"}'))
    arguments = [chunk["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for chunk in (first, second)]
    assert "".join(arguments) == '{"email":"me@x.com"}'


def test_text_still_held_when_stream_ends_is_sent() -> None:
    redaction = PiiRedaction()
    redaction.redact_text("9876543210")
    restorer = redaction.stream_restorer()
    assert restorer is not None
    restorer.rewrite(content_chunk("see [PHONE_1"))
    leftover = restorer.drain({"id": "c", "model": "m"})
    assert leftover is not None
    assert leftover["choices"][0]["delta"]["content"] == "[PHONE_1"


def test_streamed_reasoning_is_restored_too() -> None:
    redaction = PiiRedaction()
    redaction.redact_text("9876543210")
    restorer = redaction.stream_restorer()
    assert restorer is not None
    chunk = {"choices": [{"index": 0, "delta": {"reasoning": "call [PHONE_1]"}, "finish_reason": None}]}
    assert restorer.rewrite(chunk)["choices"][0]["delta"]["reasoning"] == "call 9876543210"


def test_no_personal_data_means_no_stream_rewriting() -> None:
    assert PiiRedaction().stream_restorer() is None
