from collections.abc import AsyncIterator
from typing import Any

import orjson

from gateway.providers.base import ChatBody, ChunkStream, ProviderError

SSE_DONE = b"data: [DONE]\n\n"


def encode_sse_event(payload: dict[str, Any]) -> bytes:
    return b"data: " + orjson.dumps(payload) + b"\n\n"


def is_usage_only(chunk: ChatBody) -> bool:
    return not chunk.get("choices") and bool(chunk.get("usage"))


async def relay_as_sse(
    first_chunk: ChatBody, remaining_chunks: ChunkStream, client_wants_usage: bool
) -> AsyncIterator[bytes]:
    try:
        yield encode_sse_event(first_chunk)
        async for chunk in remaining_chunks:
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
