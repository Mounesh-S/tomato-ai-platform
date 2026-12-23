import asyncio
import threading
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from gateway.caching.cache_key import CacheKey
from gateway.caching.response_cache import CacheResult, ResponseCache
from gateway.caching.text_embedder import EmbedderBusyError, FastEmbedTextEmbedder


class SlowModel:
    def __init__(self) -> None:
        self.release = threading.Event()

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.release.wait(timeout=5)
        return [[1.0, 0.0] for _ in texts]


def embedder_with(model: SlowModel, max_pending: int, monkeypatch: pytest.MonkeyPatch) -> FastEmbedTextEmbedder:
    monkeypatch.setattr("gateway.caching.text_embedder.TextEmbedding", lambda *args, **kwargs: model)
    return FastEmbedTextEmbedder("test-model", Path("/nowhere"), threads=1, max_pending=max_pending)


async def test_embedder_refuses_beyond_its_waiting_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    model = SlowModel()
    embedder = embedder_with(model, max_pending=2, monkeypatch=monkeypatch)
    waiting = [asyncio.create_task(embedder.embed(f"question {number}")) for number in range(2)]
    await asyncio.sleep(0)
    with pytest.raises(EmbedderBusyError):
        await embedder.embed("one too many")
    model.release.set()
    assert await asyncio.gather(*waiting) == [[1.0, 0.0], [1.0, 0.0]]
    assert await embedder.embed("room again") == [1.0, 0.0]


async def test_busy_embedder_turns_the_lookup_into_a_quiet_miss() -> None:
    postgres_pool = AsyncMock()
    postgres_pool.fetchval.return_value = None
    busy_embedder = AsyncMock()
    busy_embedder.embed.side_effect = EmbedderBusyError
    cache = ResponseCache(postgres_pool, busy_embedder, cleanup_interval_s=600)
    cache_key = CacheKey(exact_hash=b"e", scope_hash=b"s", question="hello", threshold=0.9, ttl_s=60)

    lookup = await cache.lookup(uuid.uuid4(), cache_key)

    assert lookup.result is CacheResult.MISS
    assert lookup.question_embedding is None
    postgres_pool.fetchrow.assert_not_called()
