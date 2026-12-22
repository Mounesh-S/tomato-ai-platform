from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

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


# Called once when a stream ends, however it ends.
StreamEndCallback = Callable[[StreamSummary], None]


def encode_sse_event(payload: dict[str, Any]) -> bytes:
    return b"data: " + orjson.dumps(payload) + b"\n\n"


def is_usage_only(chunk: ChatBody) -> bool:
    return not chunk.get("choices") and bool(chunk.get("usage"))


async def relay_as_sse(
    first_chunk: ChatBody,
    remaining_chunks: ChunkStream,
    client_wants_usage: bool,
    on_stream_end: StreamEndCallback,
) -> AsyncIterator[bytes]:
    provider_usage: object = first_chunk.get("usage")
    answer_characters = 0
    outcome, error_message = StreamOutcome.CLIENT_GONE, None
    try:
        chunk = first_chunk
        yield encode_sse_event(chunk)
        answer_characters += answer_characters_in_chunk(chunk)
        async for chunk in remaining_chunks:
            answer_characters += answer_characters_in_chunk(chunk)
            provider_usage = chunk.get("usage") or provider_usage
            # We always ask providers for usage; pass it on only if the client asked too.
            if is_usage_only(chunk) and not client_wants_usage:
                continue
            yield encode_sse_event(chunk)
        outcome = StreamOutcome.COMPLETED
        yield SSE_DONE
    except ProviderError as error:
        outcome, error_message = StreamOutcome.PROVIDER_ERROR, str(error)
        # Headers are already sent, so a failure mid-stream can only be reported inside the stream.
        yield encode_sse_event({"error": {"type": "provider_error", "message": str(error), "code": "provider_error"}})
        yield SSE_DONE
    finally:
        await remaining_chunks.aclose()
        on_stream_end(StreamSummary(outcome, provider_usage, answer_characters, error_message))
