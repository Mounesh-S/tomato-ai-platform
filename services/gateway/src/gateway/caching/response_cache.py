import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass
from enum import StrEnum

import asyncpg
import orjson

from gateway.caching.cache_key import CacheKey
from gateway.caching.text_embedder import EmbedderBusyError, TextEmbedder
from gateway.providers.base import ChatBody

logger = logging.getLogger("response_cache")

FIND_EXACT_ANSWER = """
SELECT answer FROM cache_entries
WHERE team_id = $1 AND exact_hash = $2 AND expires_at > now()
ORDER BY created_at DESC LIMIT 1
"""
FIND_CLOSEST_ANSWER = """
SELECT answer, 1 - (question_embedding <=> $3::vector) AS similarity FROM cache_entries
WHERE team_id = $1 AND scope_hash = $2 AND expires_at > now() AND question_embedding IS NOT NULL
ORDER BY question_embedding <=> $3::vector LIMIT 1
"""
SAVE_ANSWER = """
INSERT INTO cache_entries (team_id, scope_hash, exact_hash, question_embedding, answer, expires_at)
VALUES ($1, $2, $3, $4::vector, $5::jsonb, now() + make_interval(secs => $6))
"""
DELETE_EXPIRED = "DELETE FROM cache_entries WHERE expires_at < now()"
# Cache trouble must never fail a request: it only means a model call we could have skipped.
CACHE_ERRORS = (OSError, TimeoutError, asyncpg.PostgresError, RuntimeError, ValueError)


class CacheResult(StrEnum):
    EXACT_HIT = "exact_hit"
    SEMANTIC_HIT = "semantic_hit"
    MISS = "miss"


@dataclass(frozen=True, slots=True)
class CacheLookup:
    result: CacheResult
    answer: ChatBody | None = None
    # Kept from a miss, so saving the new answer doesn't embed the question twice.
    question_embedding: list[float] | None = None


def vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{value:.6f}" for value in embedding) + "]"


class ResponseCache:
    # Answers saved per team in Postgres: exact repeats first, then questions that mean the same thing.
    def __init__(self, postgres_pool: asyncpg.Pool, text_embedder: TextEmbedder, cleanup_interval_s: float) -> None:
        self._postgres_pool = postgres_pool
        self._text_embedder = text_embedder
        self._cleanup_interval_s = cleanup_interval_s
        self._cleanup_task: asyncio.Task[None] | None = None
        self._pending_saves: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        self._cleanup_task = asyncio.create_task(self._delete_expired_forever())

    async def stop(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task
        if self._pending_saves:
            await asyncio.gather(*self._pending_saves, return_exceptions=True)

    async def lookup(self, team_id: uuid.UUID, cache_key: CacheKey) -> CacheLookup:
        try:
            exact_answer = await self._postgres_pool.fetchval(FIND_EXACT_ANSWER, team_id, cache_key.exact_hash)
            if exact_answer is not None:
                return CacheLookup(CacheResult.EXACT_HIT, orjson.loads(exact_answer))
            if cache_key.question is None:
                return CacheLookup(CacheResult.MISS)
            question_embedding = await self._text_embedder.embed(cache_key.question)
            closest = await self._postgres_pool.fetchrow(
                FIND_CLOSEST_ANSWER, team_id, cache_key.scope_hash, vector_literal(question_embedding)
            )
        except EmbedderBusyError:
            # Under a burst only the meaning match is skipped; exact repeats were already checked.
            return CacheLookup(CacheResult.MISS)
        except CACHE_ERRORS as error:
            logger.warning("cache lookup failed, answering without it: %r", error)
            return CacheLookup(CacheResult.MISS)
        if closest is not None and closest["similarity"] >= cache_key.threshold:
            return CacheLookup(CacheResult.SEMANTIC_HIT, orjson.loads(closest["answer"]))
        return CacheLookup(CacheResult.MISS, question_embedding=question_embedding)

    def save_in_background(
        self, team_id: uuid.UUID, cache_key: CacheKey, cache_lookup: CacheLookup, answer: ChatBody
    ) -> None:
        save_task = asyncio.create_task(self.save(team_id, cache_key, cache_lookup, answer))
        self._pending_saves.add(save_task)
        save_task.add_done_callback(self._pending_saves.discard)

    async def save(self, team_id: uuid.UUID, cache_key: CacheKey, cache_lookup: CacheLookup, answer: ChatBody) -> None:
        embedding = cache_lookup.question_embedding
        try:
            await self._postgres_pool.execute(
                SAVE_ANSWER,
                team_id,
                cache_key.scope_hash,
                cache_key.exact_hash,
                vector_literal(embedding) if embedding is not None else None,
                orjson.dumps(answer).decode(),
                float(cache_key.ttl_s),
            )
        except CACHE_ERRORS as error:
            logger.warning("could not save answer to cache: %r", error)

    async def _delete_expired_forever(self) -> None:
        while True:
            await asyncio.sleep(self._cleanup_interval_s)
            try:
                await self._postgres_pool.execute(DELETE_EXPIRED)
            except CACHE_ERRORS as error:
                logger.warning("could not delete expired cache entries: %r", error)
