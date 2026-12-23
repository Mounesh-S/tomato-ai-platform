from gateway.providers.base import ChatBody, ChunkStream
from gateway.sse import StreamOutcome, StreamSummary, relay_as_sse


def chunk(content: str, finish_reason: str | None = None) -> ChatBody:
    return {"model": "alpha", "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish_reason}]}


async def provider_chunks(*chunks: ChatBody) -> ChunkStream:
    for provider_chunk in chunks:
        yield provider_chunk


async def relay(first: ChatBody, *rest: ChatBody) -> tuple[bytes, StreamSummary]:
    summaries: list[StreamSummary] = []
    events = [event async for event in relay_as_sse(first, provider_chunks(*rest), False, summaries.append)]
    return b"".join(events), summaries[0]


async def test_a_stream_with_a_finish_reason_is_complete() -> None:
    _, summary = await relay(chunk("Hel"), chunk("lo", "stop"))
    assert summary.outcome is StreamOutcome.COMPLETED
    assert summary.answer_text == "Hello"


async def test_a_stream_cut_off_before_its_finish_reason_is_a_provider_error() -> None:
    events, summary = await relay(chunk("Hel"), chunk("lo"))
    assert summary.outcome is StreamOutcome.PROVIDER_ERROR
    assert b"stream ended before the answer finished" in events
