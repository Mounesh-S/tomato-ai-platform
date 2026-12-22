from dataclasses import dataclass
from typing import Any

import orjson

CHARACTERS_PER_TOKEN = 4


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    # True when the provider sent no usage and we counted characters instead.
    estimated: bool

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
            self.estimated or other.estimated,
        )


def answer_characters_in_chunk(chunk: dict[str, Any]) -> int:
    character_count = 0
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        character_count += len(delta.get("content") or "")
        for tool_call in delta.get("tool_calls") or []:
            character_count += len((tool_call.get("function") or {}).get("arguments") or "")
    return character_count


def answer_characters_in_completion(completion: dict[str, Any]) -> int:
    character_count = 0
    for choice in completion.get("choices") or []:
        message = choice.get("message") or {}
        character_count += len(message.get("content") or "")
        for tool_call in message.get("tool_calls") or []:
            character_count += len((tool_call.get("function") or {}).get("arguments") or "")
    return character_count


def estimate_tokens(character_count: int) -> int:
    return max(1, character_count // CHARACTERS_PER_TOKEN)


def estimate_prompt_tokens(chat_body: dict[str, Any]) -> int:
    prompt_parts = {"messages": chat_body.get("messages"), "tools": chat_body.get("tools")}
    return estimate_tokens(len(orjson.dumps(prompt_parts)))


def usage_from_provider(provider_usage: object) -> TokenUsage | None:
    if not isinstance(provider_usage, dict) or not provider_usage:
        return None
    prompt_tokens = int(provider_usage.get("prompt_tokens") or 0)
    completion_tokens = int(provider_usage.get("completion_tokens") or 0)
    total_tokens = int(provider_usage.get("total_tokens") or 0)
    # Gemini bills hidden "thinking" tokens: they show up only in total_tokens.
    return TokenUsage(prompt_tokens, max(completion_tokens, total_tokens - prompt_tokens), estimated=False)


def usage_or_estimate(provider_usage: object, chat_body: dict[str, Any], answer_characters: int) -> TokenUsage:
    reported_usage = usage_from_provider(provider_usage)
    if reported_usage is not None:
        return reported_usage
    return TokenUsage(estimate_prompt_tokens(chat_body), estimate_tokens(answer_characters), estimated=True)
