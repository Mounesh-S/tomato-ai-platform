import functools
import re
import unicodedata
from typing import Any

from gateway.errors import GatewayError

# Characters that split a word for the matcher but not for the model, like a zero-width space or soft hyphen.
INVISIBLE_CHARACTERS = re.compile("[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


@functools.lru_cache(maxsize=1024)
def blocked_topic_pattern(blocked_topics: tuple[str, ...]) -> re.Pattern[str] | None:
    # A topic matches as whole words at word starts: "crypto" catches "Cryptocurrency" but not "encrypt".
    topics = [topic for topic in blocked_topics if topic.split()]
    if not topics:
        return None
    phrases = (r"\W+".join(re.escape(word) for word in topic.split()) for topic in topics)
    return re.compile(r"\b(?:" + "|".join(f"({phrase})" for phrase in phrases) + ")", re.IGNORECASE)


def user_text(messages: list[dict[str, Any]]) -> str:
    text_parts = []
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            text_parts.extend(part["text"] for part in content if isinstance(part, dict) and "text" in part)
    # NFKC turns look-alike forms, such as full-width letters, into plain ones.
    return INVISIBLE_CHARACTERS.sub("", unicodedata.normalize("NFKC", "\n".join(str(part) for part in text_parts)))


def reject_blocked_topics(blocked_topics: tuple[str, ...], messages: list[dict[str, Any]]) -> None:
    pattern = blocked_topic_pattern(blocked_topics)
    if pattern is None:
        return
    match = pattern.search(user_text(messages))
    if match is None:
        return
    matched_topic = [topic for topic in blocked_topics if topic.split()][(match.lastindex or 1) - 1]
    raise GatewayError(400, "blocked_topic", f"This request is about a topic your team has blocked: {matched_topic}")
