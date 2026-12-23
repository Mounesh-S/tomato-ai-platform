from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

import orjson

from gateway.limits.token_usage import answer_characters_in_chunk
from gateway.providers.base import ChatBody, ChunkStream, ProviderError

SSE_DONE = b"data: [DONE]\n\n"


class StreamOutcome(StrEnum):
    COMPLETED = "completed"
    PROVIDER_ERROR = "provider_error"
    CLIENT_GONE = "client_gone"


@dataclass(frozen=True, slots=True)
class StreamSummary:
    outcome: StreamOutcome
    provider_usage: object
    answer_characters: int
    error_message: str | None = None
    # The first choice's full text and finish reason, so a finished stream can be saved to the cache.
    answer_text: str = ""
    finish_reason: str | None = None


# Called once when a stream ends, however it ends.
StreamEndCallback = Callable[[StreamSummary], None]


class ChunkRewriter(Protocol):
    def rewrite(self, chunk: ChatBody) -> ChatBody: ...

    def drain(self, last_chunk: ChatBody) -> ChatBody | None: ...


def encode_sse_event(payload: dict[str, Any]) -> bytes:
    return b"data: " + orjson.dumps(payload) + b"\n\n"


def collect_first_choice(chunk: ChatBody, answer_parts: list[str]) -> str | None:
    for choice in chunk.get("choices") or []:
        if (choice.get("index") or 0) == 0:
            content = (choice.get("delta") or {}).get("content")
            if isinstance(content, str):
                answer_parts.append(content)
            finish_reason: str | None = choice.get("finish_reason")
            return finish_reason
    return None


def is_usage_only(chunk: ChatBody) -> bool:
    return not chunk.get("choices") and bool(chunk.get("usage"))


async def relay_as_sse(
    first_chunk: ChatBody,
    remaining_chunks: ChunkStream,
    client_wants_usage: bool,
    on_stream_end: StreamEndCallback,
    chunk_rewriter: ChunkRewriter | None = None,
) -> AsyncIterator[bytes]:
    provider_usage: object = first_chunk.get("usage")
    answer_characters = 0
    answer_parts: list[str] = []
    finish_reason: str | None = None
    outcome, error_message = StreamOutcome.CLIENT_GONE, None
    try:
        chunk = chunk_rewriter.rewrite(first_chunk) if chunk_rewriter else first_chunk
        yield encode_sse_event(chunk)
        answer_characters += answer_characters_in_chunk(chunk)
        finish_reason = collect_first_choice(chunk, answer_parts) or finish_reason
        async for provider_chunk in remaining_chunks:
            chunk = chunk_rewriter.rewrite(provider_chunk) if chunk_rewriter else provider_chunk
            answer_characters += answer_characters_in_chunk(chunk)
            finish_reason = collect_first_choice(chunk, answer_parts) or finish_reason
            provider_usage = chunk.get("usage") or provider_usage
            # We always ask providers for usage; pass it on only if the client asked too.
            if is_usage_only(chunk) and not client_wants_usage:
                continue
            yield encode_sse_event(chunk)
        held_back_chunk = chunk_rewriter.drain(chunk) if chunk_rewriter else None
        if held_back_chunk:
            yield encode_sse_event(held_back_chunk)
        if finish_reason is None:
            # The provider hung up mid-answer: what was sent is only part of one, so it must not count or be cached.
            raise ProviderError(str(first_chunk.get("model") or "provider"), "stream ended before the answer finished")
        outcome = StreamOutcome.COMPLETED
        yield SSE_DONE
    except ProviderError as error:
        outcome, error_message = StreamOutcome.PROVIDER_ERROR, str(error)
        # Headers are already sent, so a failure mid-stream can only be reported inside the stream.
        yield encode_sse_event({"error": {"type": "provider_error", "message": str(error), "code": "provider_error"}})
        yield SSE_DONE
    finally:
        await remaining_chunks.aclose()
        on_stream_end(
            StreamSummary(
                outcome, provider_usage, answer_characters, error_message, "".join(answer_parts), finish_reason
            )
        )


def completion_as_chunks(completion: ChatBody, client_wants_usage: bool) -> list[ChatBody]:
    # Replays a finished answer as a stream, for streams that had to be checked in full first.
    chunk_base = {
        "id": completion.get("id"),
        "object": "chat.completion.chunk",
        "created": completion.get("created"),
        "model": completion.get("model"),
    }
    chunks = []
    for choice in completion.get("choices") or []:
        message = choice.get("message") or {}
        delta: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
        if message.get("tool_calls"):
            delta["tool_calls"] = [
                {"index": call_index, **tool_call} for call_index, tool_call in enumerate(message["tool_calls"])
            ]
        choice_index = choice.get("index") or 0
        chunks.append({**chunk_base, "choices": [{"index": choice_index, "delta": delta, "finish_reason": None}]})
        chunks.append(
            {
                **chunk_base,
                "choices": [{"index": choice_index, "delta": {}, "finish_reason": choice.get("finish_reason")}],
            }
        )
    if client_wants_usage and completion.get("usage"):
        chunks.append({**chunk_base, "choices": [], "usage": completion["usage"]})
    return chunks


async def replay_as_sse(chunks: list[ChatBody]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield encode_sse_event(chunk)
    yield SSE_DONE
