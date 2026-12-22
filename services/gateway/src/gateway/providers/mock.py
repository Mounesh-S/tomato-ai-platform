import asyncio
import time
import uuid
from typing import Any

from gateway.providers.base import ChatBody
from tomato_common.provider_catalog import ModelConfig

CHARACTERS_PER_TOKEN = 4


def last_user_text(chat_body: ChatBody) -> str:
    for message in reversed(chat_body["messages"]):
        if message.get("role") == "user" and isinstance(message.get("content"), str):
            return str(message["content"])
    return ""


def wants_tool_call(chat_body: ChatBody) -> bool:
    # Call a tool first; once the tool result is back, answer in text like a real model would.
    return bool(chat_body.get("tools")) and chat_body["messages"][-1].get("role") != "tool"


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARACTERS_PER_TOKEN)


class MockProvider:
    # Fake provider for local development and load tests: fixed latency, OpenAI-shaped replies.
    def __init__(self, name: str, latency_ms: int) -> None:
        self.name = name
        self._latency_s = latency_ms / 1000

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody:
        await asyncio.sleep(self._latency_s)
        calls_tool = wants_tool_call(chat_body)
        reply_text = "" if calls_tool else f"Mock reply to: {last_user_text(chat_body)[:200]}"
        message: dict[str, Any] = {"role": "assistant", "content": reply_text or None}
        if calls_tool:
            message["tool_calls"] = [self._first_tool_call(chat_body)]
        prompt_tokens = sum(estimate_tokens(str(m.get("content") or "")) for m in chat_body["messages"])
        completion_tokens = estimate_tokens(reply_text)
        return {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model.id,
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls_tool else "stop"}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }

    def _first_tool_call(self, chat_body: ChatBody) -> dict[str, Any]:
        tool_name = chat_body["tools"][0]["function"]["name"]
        return {
            "id": f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": tool_name, "arguments": "{}"},
        }

    async def close(self) -> None:
        return None
