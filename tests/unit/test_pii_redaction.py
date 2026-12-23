import time
import uuid

import pytest

from gateway.guardrails.pii_redaction import PLACEHOLDER_NOTE, PiiRedaction, pseudonymous_user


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
    assert messages[0] == {"role": "system", "content": PLACEHOLDER_NOTE}
    assert messages[1]["content"][0]["text"] == "refund to [EMAIL_1]"
    assert messages[2]["tool_calls"][0]["function"]["arguments"] == '{"phone":"[PHONE_1]"}'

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


@pytest.mark.parametrize(
    ("text", "redacted"),
    [
        ("मेरा फ़ोन ९८७६५४३२१० है", "मेरा फ़ोन [PHONE_1] है"),
        ("नंबर +९१ ९८७६५ ४३२१० पर कॉल करें", "नंबर [PHONE_1] पर कॉल करें"),
        ("मिला-जुला 98७६5४3210", "मिला-जुला [PHONE_1]"),
        ("आधार २३४५ ६७८९ ०१२३ है", "आधार [AADHAAR_1] है"),
        ("मेरा नाम राहुल शर्मा है", "मेरा नाम [NAME_1] है"),
        ("मेरा नाम है राहुल", "मेरा नाम है [NAME_1]"),
        ("नाम: Asha Rao, फ़ोन 9876543210", "नाम: [NAME_1], फ़ोन [PHONE_1]"),
        ("ग्राहक का नाम सुनीता देवी और ऑर्डर 1042", "ग्राहक का नाम [NAME_1] और ऑर्डर 1042"),
        ("पता: 12 एमजी रोड, पुणे 411001। जल्दी भेजें", "पता: [ADDRESS_1]। जल्दी भेजें"),
        ("मेरा पता 4 पार्क स्ट्रीट, कोलकाता है।", "मेरा पता [ADDRESS_1] है।"),
        ("पता: 7 लेक व्यू, भोपाल, मोबाइल 9123456780", "पता: [ADDRESS_1], मोबाइल [PHONE_1]"),
    ],
)
def test_hindi_digits_and_hindi_labels_are_hidden(text: str, redacted: str) -> None:
    redaction = PiiRedaction()
    assert redaction.redact_text(text) == redacted
    assert redaction.restore_text(redacted) == text


@pytest.mark.parametrize(
    "text",
    [
        "इनाम राशि ₹500 है",
        "मुझे पता नहीं कि ऑर्डर कब आएगा",
        "इस प्रोडक्ट का नाम क्या है?",
        "मेरा नाम दोहराओ।",
        "मेरा नाम भी बताइए",
        "ऑर्डर १०४२ की कीमत ₹२४९९ है",
        "पिनकोड ५६०००१",
    ],
)
def test_ordinary_hindi_text_is_left_alone(text: str) -> None:
    assert PiiRedaction().redact_text(text) == text


def test_the_model_is_told_to_copy_placeholders_only_when_something_was_hidden() -> None:
    plain = [{"role": "user", "content": "where is order 1042?"}]
    assert PiiRedaction().redact_messages(plain) == plain

    with_phone = PiiRedaction().redact_messages([{"role": "user", "content": "my phone is 9876543210"}])
    assert with_phone[0] == {"role": "system", "content": PLACEHOLDER_NOTE}
    assert with_phone[1]["content"] == "my phone is [PHONE_1]"

    with_system = PiiRedaction().redact_messages(
        [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "call 9876543210"}]
    )
    assert with_system[0]["content"] == f"Be brief.\n\n{PLACEHOLDER_NOTE}"
    assert len(with_system) == 2


LONG_RUNS = ["a" * 200_000, "x@" * 100_000, "a1 " * 70_000]


@pytest.mark.parametrize("text", LONG_RUNS, ids=["letters", "at-signs", "short-ids"])
def test_redaction_stays_fast_on_long_runs(text: str) -> None:
    started_at = time.perf_counter()
    PiiRedaction().redact_text(text)
    assert time.perf_counter() - started_at < 0.5


def test_the_user_field_becomes_a_stable_id_that_hides_the_value_and_differs_per_team() -> None:
    team_a, team_b = uuid.uuid4(), uuid.uuid4()
    pseudonym = pseudonymous_user(team_a, "asha.k@gmail.com")

    assert pseudonym == pseudonymous_user(team_a, "asha.k@gmail.com")
    assert pseudonym != pseudonymous_user(team_b, "asha.k@gmail.com")
    assert "asha" not in pseudonym


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("card 4111 1111 1111 1111 expiring", "card [CARD_1] expiring"),
        ("amex 3782-822463-10005", "amex [CARD_1]"),
        ("pay asha@okhdfc or 9876543210@ybl", "pay [UPI_1] or [UPI_2]"),
        ("order 1234567890123456 shipped", "order 1234567890123456 shipped"),
        ("meet @ 5pm", "meet @ 5pm"),
    ],
)
def test_cards_pass_their_checksum_and_upi_ids_are_masked(text: str, expected: str) -> None:
    assert PiiRedaction().redact_text(text) == expected


def test_a_masked_card_comes_back_whole_in_the_answer() -> None:
    redaction = PiiRedaction()
    masked = redaction.redact_text("charge 4111 1111 1111 1111")

    assert redaction.restore_text(masked) == "charge 4111 1111 1111 1111"
