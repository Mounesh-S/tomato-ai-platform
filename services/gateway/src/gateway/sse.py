from collections.abc import AsyncIterator, Callable
from typing import Any

import orjson

from gateway.limits.token_usage import answer_characters_in_chunk
from gateway.providers.base import ChatBody, ChunkStream, ProviderError

SSE_DONE = b"data: [DONE]\n\n"

# Called once when a stream ends (finished, failed or client gone): provider usage, answer characters.
StreamEndCallback = Callable[[object, int], None]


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
        yield SSE_DONE
    except ProviderError as error:
        # Headers are already sent, so a failure mid-stream can only be reported inside the stream.
        yield encode_sse_event({"error": {"type": "provider_error", "message": str(error), "code": "provider_error"}})
        yield SSE_DONE
    finally:
        await remaining_chunks.aclose()
        on_stream_end(provider_usage, answer_characters)
