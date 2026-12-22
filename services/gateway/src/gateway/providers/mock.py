import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any

import orjson

from gateway.providers.base import ChatBody, ChunkStream
from tomato_common.provider_catalog import ModelConfig

CHARACTERS_PER_TOKEN = 4
STREAM_PIECES = 8


@dataclass(frozen=True, slots=True)
class MockReply:
    text: str
    tool_call: dict[str, Any] | None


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


def split_into_pieces(text: str, piece_count: int) -> list[str]:
    piece_size = max(1, len(text) // piece_count)
    return [text[start : start + piece_size] for start in range(0, len(text), piece_size)]


class MockProvider:
    # Fake provider for local development and load tests: fixed latency, OpenAI-shaped replies.
    def __init__(self, name: str, latency_ms: int) -> None:
        self.name = name
        self._latency_s = latency_ms / 1000

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody:
        await asyncio.sleep(self._latency_s)
        reply = self._build_reply(chat_body)
        message: dict[str, Any] = {"role": "assistant", "content": reply.text or None}
        if reply.tool_call:
            message["tool_calls"] = [reply.tool_call]
        return {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model.id,
            "choices": [{"index": 0, "message": message, "finish_reason": self._finish_reason(reply)}],
            "usage": self._usage(chat_body, reply),
        }

    async def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream:
        reply = self._build_reply(chat_body)
        chunk_fields = {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model.id,
        }
        pause_s = self._latency_s / STREAM_PIECES

        def chunk_with(delta: dict[str, Any], finish_reason: str | None = None) -> ChatBody:
            return {**chunk_fields, "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}

        await asyncio.sleep(pause_s)
        yield chunk_with({"role": "assistant", "content": ""})
        if reply.tool_call:
            # Arguments arrive in pieces, as real providers send them.
            function = reply.tool_call["function"]
            yield chunk_with(
                {"tool_calls": [{**reply.tool_call, "index": 0, "function": {**function, "arguments": ""}}]}
            )
            for arguments_piece in split_into_pieces(function["arguments"], STREAM_PIECES):
                await asyncio.sleep(pause_s)
                yield chunk_with({"tool_calls": [{"index": 0, "function": {"arguments": arguments_piece}}]})
        else:
            for text_piece in split_into_pieces(reply.text, STREAM_PIECES):
                await asyncio.sleep(pause_s)
                yield chunk_with({"content": text_piece})
        yield chunk_with({}, self._finish_reason(reply))
        yield {**chunk_fields, "choices": [], "usage": self._usage(chat_body, reply)}

    def _build_reply(self, chat_body: ChatBody) -> MockReply:
        if not wants_tool_call(chat_body):
            return MockReply(text=f"Mock reply to: {last_user_text(chat_body)[:200]}", tool_call=None)
        tool_name = chat_body["tools"][0].get("function", {}).get("name", "tool")
        tool_call = {
            "id": f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": tool_name, "arguments": orjson.dumps({"query": last_user_text(chat_body)}).decode()},
        }
        return MockReply(text="", tool_call=tool_call)

    def _finish_reason(self, reply: MockReply) -> str:
        return "tool_calls" if reply.tool_call else "stop"

    def _usage(self, chat_body: ChatBody, reply: MockReply) -> dict[str, int]:
        prompt_tokens = sum(estimate_tokens(str(message.get("content") or "")) for message in chat_body["messages"])
        completion_tokens = estimate_tokens(reply.text or str(reply.tool_call))
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }

    async def close(self) -> None:
        return None
