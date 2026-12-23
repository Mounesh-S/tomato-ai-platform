import hashlib
import re
from dataclasses import dataclass
from typing import Any

import orjson

from gateway.providers.base import ChatBody
from gateway.team_lookup import RoutePolicy

# Request fields that never change the answer, so they stay out of the key.
NON_ANSWER_FIELDS = frozenset({"messages", "stream", "stream_options", "user", "metadata"})
# Numbers and IDs must match exactly: "What is 2+2?" and "What is 2+3?" mean almost the same to the model.
# Starting only where a letter run starts keeps long letter runs linear instead of quadratic.
LITERAL_TOKENS = re.compile(r"(?<![A-Za-z])[A-Za-z]*\d[\w.]*(?:\s*[-+*/^%=<>]\s*[A-Za-z]*\d[\w.]*)*")
# Words that flip a question's meaning but barely move its embedding ("turn on" vs "turn off"), so they must match too.
NEGATED_VERB = re.compile(
    r"\b(?:do|does|did|is|are|was|were|ca|wo|should|would|could|have|has|had|must|need)n['\u2019]?t\b", re.I
)
FLIP_WORDS = (
    "not|no|never|none|nothing|nobody|neither|nor|without|cannot|on|off|yes|true|false|"
    "enabled?|disabled?|enables|disables|allow(?:ed|s)?|deny|denied|block(?:ed|s)?|unblock(?:ed|s)?|"
    "safe|unsafe|approved?|approves|reject(?:ed|s)?|accept(?:ed|s)?|declined?|add|remove|start|stop|"
    "open|close|lock|unlock|increase|decrease|include|exclude|before|after|buy|sell|more|less|"
    "higher|lower|above|below|min(?:imum)?|max(?:imum)?|legal|illegal|valid|invalid|correct|incorrect|"
    "possible|impossible"
)
FLIP_WORD = re.compile(rf"\b(?:{FLIP_WORDS})\b", re.I)
# Hindi: not, don't, off, on; Devanagari vowel signs are not \w, so word edges are spelled out.
HINDI_FLIP_WORD = re.compile(r"(?<![\u0900-\u097F])(?:नहीं|मत|ना|न|बंद|चालू)(?![\u0900-\u097F])")


@dataclass(frozen=True, slots=True)
class CacheKey:
    exact_hash: bytes
    # Everything around the last question; only answers with the same scope are compared by meaning.
    scope_hash: bytes
    question: str | None
    threshold: float
    ttl_s: int


def last_user_question(messages: list[dict[str, Any]]) -> str | None:
    last_message = messages[-1]
    if last_message.get("role") != "user":
        return None
    content = last_message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and all(isinstance(part, dict) and part.get("type") == "text" for part in content):
        return "\n".join(str(part.get("text", "")) for part in content)
    return None


def literal_tokens(question: str) -> list[str]:
    return [re.sub(r"\s+", "", token).lower() for token in LITERAL_TOKENS.findall(question)]


def meaning_flip_words(question: str) -> list[str]:
    words = ["not" for _ in NEGATED_VERB.finditer(question)] + [word.lower() for word in FLIP_WORD.findall(question)]
    return sorted(words + HINDI_FLIP_WORD.findall(question))


def is_cacheable(chat_body: ChatBody, max_temperature: float) -> bool:
    # Tool use acts on the world and random answers are meant to differ, so neither is reused.
    if chat_body.get("tools") or chat_body.get("functions"):
        return False
    if any(message.get("role") == "tool" or message.get("tool_calls") for message in chat_body["messages"]):
        return False
    if (chat_body.get("n") or 1) > 1:
        return False
    temperature = chat_body.get("temperature")
    return not (isinstance(temperature, int | float) and temperature > max_temperature)


def cache_key_for(chat_body: ChatBody, route: RoutePolicy, requested_model: str) -> CacheKey:
    answer_settings = {name: value for name, value in chat_body.items() if name not in NON_ANSWER_FIELDS}
    settings_part = orjson.dumps(
        {
            "route": [route.name, route.strategy, route.candidate_models],
            "model": requested_model,
            "settings": answer_settings,
        },
        option=orjson.OPT_SORT_KEYS,
    )
    messages = chat_body["messages"]
    question = last_user_question(messages)
    exact_hash = hashlib.sha256(settings_part + orjson.dumps(messages, option=orjson.OPT_SORT_KEYS)).digest()
    scope_parts = [settings_part, orjson.dumps(messages[:-1], option=orjson.OPT_SORT_KEYS)]
    if question is not None:
        scope_parts.append(orjson.dumps([literal_tokens(question), meaning_flip_words(question)]))
    return CacheKey(
        exact_hash=exact_hash,
        scope_hash=hashlib.sha256(b"\x00".join(scope_parts)).digest(),
        question=question,
        threshold=route.cache_threshold,
        ttl_s=route.cache_ttl_s,
    )
