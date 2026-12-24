import hashlib
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from gateway.providers.base import ChatBody


@dataclass(frozen=True, slots=True)
class PiiKind:
    label: str
    pattern: str
    # Words that announce the value, like "मेरा नाम"; they stay in the text and only the value is hidden.
    cue: str | None = None
    # A check the regex can't do, like a card's checksum; a match that fails it is left as it is.
    is_value: Callable[[str], bool] | None = None

    @property
    def value_group(self) -> str:
        return f"{self.label}_value"

    def regex(self) -> str:
        if self.cue is None:
            return f"(?P<{self.label}>{self.pattern})"
        return f"(?P<{self.label}>(?:{self.cue})(?P<{self.value_group}>{self.pattern}))"


DEVANAGARI_LETTERS = r"\u0900-\u0963\u0971-\u097F"
WORD_END = r"(?=[\s।,.!?:;]|$)"
# Labels of other fields; "फ़ोन" is typed both with a separate nukta and as one character.
FIELD_LABELS = "फ\u093cोन|\u095eोन|फोन|मोबाइल|नंबर|पता|ईमेल|आधार|पैन"
# Verbs and fillers that follow a name label without being a name, as in "मेरा नाम बताओ" (tell my name).
NOT_NAMES = "है|हैं|था|थी|और|क्या|भी|नहीं|याद|बताओ|बताइए|बताएं|बताना|दोहराओ|दोहराइए|दोहराएं|लिखो|लिखिए|बदलो|बदलें"
NAME_WORD = rf"(?!(?:{NOT_NAMES}|{FIELD_LABELS}){WORD_END})[{DEVANAGARI_LETTERS}A-Za-z]+"
# A label only counts after an owner ("मेरा", "ग्राहक का") or before a form colon, so "इनाम" (reward)
# or "मुझे पता नहीं" (I don't know) are left alone.
OWNER_WORDS = r"(?:मेरा|मेरी|उसका|उसकी|उनका|उनकी|ग्राहक\s+का|घर\s+का)\s+"
HINDI_LABEL_CUE = (
    rf"(?:{OWNER_WORDS}{{label}}(?:\s+है)?\s*[:\uff1a-]?\s*|(?<![{DEVANAGARI_LETTERS}]){{label}}\s*[:\uff1a-]\s*)"
)
# An address runs to the end of its sentence (a danda, a new line, a closing "है") or the next label.
ADDRESS_END = rf"(?=\s+है\s*(?:[।.!?]|$)|[\n।|]|[,\s]+(?:{FIELD_LABELS})|$)"


def passes_luhn(number: str) -> bool:
    # The checksum every card number carries, so long order or account numbers are not taken for cards.
    digits = [int(character) for character in number if character.isdigit()]
    checksum = sum(digits[-1::-2]) + sum(sum(divmod(2 * digit, 10)) for digit in digits[-2::-2])
    return checksum % 10 == 0


# Where patterns overlap, the first kind that matches names the value; either way it is hidden.
# Python's \d already matches Devanagari digits; only first-digit ranges need them spelled out.
PII_KINDS = (
    PiiKind("EMAIL", r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
    # A UPI id is an email without a dot after the @, like asha@okhdfc or 9876543210@ybl.
    PiiKind("UPI", r"(?<![\w.%+-])[\w.-]{2,256}@[A-Za-z]{2,64}(?![\w.@-])"),
    PiiKind("CARD", r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])", is_value=passes_luhn),
    PiiKind("PHONE", r"(?<![\w+])(?:\+?(?:91|९१)[ -]?|[0\u0966])?[6-9६-९](?:[ -]?\d){9}(?!\d)"),
    PiiKind("AADHAAR", r"(?<!\d)[2-9२-९]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)"),
    # Any 5 letters, 4 digits, 1 letter: test PANs like ABCDE1234F skip the real holder-type letter.
    PiiKind("PAN", r"(?i:\b[A-Z]{5}\d{4}[A-Z]\b)"),
    PiiKind("NAME", rf"{NAME_WORD}(?:\s+{NAME_WORD}){{0,2}}", HINDI_LABEL_CUE.format(label="नाम")),
    PiiKind("ADDRESS", rf"[^\n।|]{{3,160}}?{ADDRESS_END}", HINDI_LABEL_CUE.format(label="पता")),
)
PII_PATTERN = re.compile("|".join(kind.regex() for kind in PII_KINDS))
VALUE_GROUPS = {kind.label: kind.value_group for kind in PII_KINDS if kind.cue is not None}
VALUE_CHECKS = {kind.label: kind.is_value for kind in PII_KINDS if kind.is_value is not None}
PLACEHOLDER_PATTERN = re.compile(r"\[(?:" + "|".join(kind.label for kind in PII_KINDS) + r")_\d+\]")
# Text that may be the start of a placeholder cut in half by a stream chunk, like "[PHO" or "[PHONE_1".
PARTIAL_PLACEHOLDER = re.compile(r"\[[A-Z]*(?:_\d*)?")
MAX_PLACEHOLDER_LENGTH = 16
# Models otherwise invent variants like "[PHONE_1_LAST_FOUR]", which can't be put back and reach the user as is.
PLACEHOLDER_NOTE = (
    "Some personal details in this conversation were replaced with placeholders such as [PHONE_1]. "
    "Use a placeholder wherever you need that detail; in a tool argument give just the placeholder as the value, "
    'like "[PHONE_1]", and the real value is put back for you. Copy placeholders exactly as written; never change, '
    "shorten, split or invent them."
)
# Message fields that can repeat a placeholder; some models also show their reasoning to the caller.
ANSWER_TEXT_FIELDS = ("content", "reasoning", "reasoning_content")


class PiiRedaction:
    # Swaps personal data in one request for placeholders like [PHONE_1], and puts the real values
    # back into the answer. The mapping lives only in this object, for this one request.
    def __init__(self) -> None:
        self._placeholder_by_value: dict[str, str] = {}
        self._value_by_placeholder: dict[str, str] = {}
        self._count_by_label: dict[str, int] = {}

    @property
    def redacted_count(self) -> int:
        return len(self._value_by_placeholder)

    def redact_text(self, text: str) -> str:
        return PII_PATTERN.sub(self._placeholder_for, text)

    def restore_text(self, text: str) -> str:
        if not self._value_by_placeholder or "[" not in text:
            return text
        return PLACEHOLDER_PATTERN.sub(lambda match: self._value_by_placeholder.get(match[0], match[0]), text)

    def redact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        redacted_messages = [self._redact_message(message) for message in messages]
        return with_placeholder_note(redacted_messages) if self._value_by_placeholder else redacted_messages

    def restore_completion(self, completion: ChatBody) -> None:
        if not self._value_by_placeholder:
            return
        for choice in completion.get("choices") or []:
            message = choice.get("message") or {}
            for field_name in ANSWER_TEXT_FIELDS:
                if isinstance(message.get(field_name), str):
                    message[field_name] = self.restore_text(message[field_name])
            for tool_call in message.get("tool_calls") or []:
                function = tool_call.get("function") or {}
                if isinstance(function.get("arguments"), str):
                    function["arguments"] = self.restore_text(function["arguments"])

    def stream_restorer(self) -> "StreamRestorer | None":
        return StreamRestorer(self) if self._value_by_placeholder else None

    def _placeholder_for(self, match: re.Match[str]) -> str:
        label = match.lastgroup or "PII"
        value_group = VALUE_GROUPS.get(label)
        value = match[value_group] if value_group else match[0]
        is_value = VALUE_CHECKS.get(label)
        if is_value is not None and not is_value(value):
            return match[0]
        cue = match[0][: match.start(value_group) - match.start()] if value_group else ""
        return cue + self._placeholder_for_value(value, label)

    def _placeholder_for_value(self, value: str, label: str) -> str:
        placeholder = self._placeholder_by_value.get(value)
        if placeholder is None:
            self._count_by_label[label] = self._count_by_label.get(label, 0) + 1
            placeholder = f"[{label}_{self._count_by_label[label]}]"
            self._placeholder_by_value[value] = placeholder
            self._value_by_placeholder[placeholder] = value
        return placeholder

    def _redact_message(self, message: dict[str, Any]) -> dict[str, Any]:
        redacted_message = dict(message)
        content = message.get("content")
        if isinstance(content, str):
            redacted_message["content"] = self.redact_text(content)
        elif isinstance(content, list):
            redacted_message["content"] = [
                {**part, "text": self.redact_text(part["text"])}
                if isinstance(part, dict) and isinstance(part.get("text"), str)
                else part
                for part in content
            ]
        if isinstance(message.get("tool_calls"), list):
            redacted_message["tool_calls"] = [self._redact_tool_call(tool_call) for tool_call in message["tool_calls"]]
        return redacted_message

    def _redact_tool_call(self, tool_call: object) -> object:
        if not isinstance(tool_call, dict) or not isinstance(tool_call.get("function"), dict):
            return tool_call
        function = tool_call["function"]
        if not isinstance(function.get("arguments"), str):
            return tool_call
        return {**tool_call, "function": {**function, "arguments": self.redact_text(function["arguments"])}}


def with_placeholder_note(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    first = messages[0] if messages else {}
    if first.get("role") in ("system", "developer") and isinstance(first.get("content"), str):
        return [{**first, "content": f"{first['content']}\n\n{PLACEHOLDER_NOTE}"}, *messages[1:]]
    return [{"role": "system", "content": PLACEHOLDER_NOTE}, *messages]


class StreamRestorer:
    # Restores placeholders in streamed text. A placeholder can be split across chunks, so text that
    # might be the start of one is held back until the next chunk shows what it is.
    def __init__(self, redaction: PiiRedaction) -> None:
        self._redaction = redaction
        # Keyed by (choice index, text field name or tool call index).
        self._held_text: dict[tuple[int, str | int], str] = {}

    def rewrite(self, chunk: ChatBody) -> ChatBody:
        for choice in chunk.get("choices") or []:
            choice_index = choice.get("index") or 0
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                continue
            for field_name in ANSWER_TEXT_FIELDS:
                if isinstance(delta.get(field_name), str):
                    delta[field_name] = self._release((choice_index, field_name), delta[field_name])
            for tool_call in delta.get("tool_calls") or []:
                function = tool_call.get("function") or {}
                if isinstance(function.get("arguments"), str):
                    slot = (choice_index, tool_call.get("index") or 0)
                    function["arguments"] = self._release(slot, function["arguments"])
            if choice.get("finish_reason"):
                self._add_held_text(choice_index, delta)
        return chunk

    def drain(self, last_chunk: ChatBody) -> ChatBody | None:
        # Text still held when a stream ends without a finish chunk goes out in one extra chunk.
        choice_indexes = sorted({choice_index for choice_index, _ in self._held_text})
        if not choice_indexes:
            return None
        choices = []
        for choice_index in choice_indexes:
            delta: dict[str, Any] = {}
            self._add_held_text(choice_index, delta)
            choices.append({"index": choice_index, "delta": delta, "finish_reason": None})
        chunk_fields = ("id", "object", "created", "model")
        return {**{name: last_chunk[name] for name in chunk_fields if name in last_chunk}, "choices": choices}

    def _release(self, slot: tuple[int, str | int], fragment: str) -> str:
        text = self._held_text.pop(slot, "") + fragment
        hold_from = text.rfind("[")
        tail = text[hold_from:]
        if hold_from >= 0 and len(tail) <= MAX_PLACEHOLDER_LENGTH and PARTIAL_PLACEHOLDER.fullmatch(tail):
            self._held_text[slot] = tail
            text = text[:hold_from]
        return self._redaction.restore_text(text)

    def _add_held_text(self, choice_index: int, delta: dict[str, Any]) -> None:
        for slot in [slot for slot in self._held_text if slot[0] == choice_index]:
            held_text = self._redaction.restore_text(self._held_text.pop(slot))
            if isinstance(slot[1], str):
                delta[slot[1]] = (delta.get(slot[1]) or "") + held_text
                continue
            tool_calls = delta.setdefault("tool_calls", [])
            matching_call = next((call for call in tool_calls if (call.get("index") or 0) == slot[1]), None)
            if matching_call is None:
                tool_calls.append({"index": slot[1], "function": {"arguments": held_text}})
            else:
                function = matching_call.setdefault("function", {})
                function["arguments"] = (function.get("arguments") or "") + held_text


def pseudonymous_user(team_id: uuid.UUID, user: str) -> str:
    # Providers only need a stable id to spot abuse; hashed per team, an email or phone in "user" stays private.
    return "user-" + hashlib.sha256(f"{team_id}:{user}".encode()).hexdigest()[:24]
