import time
import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg
import orjson

from gateway.errors import GatewayError

DEFAULT_LABEL = "production"
MAX_CACHED_PROMPTS = 10_000

FIND_BY_LABEL = """
SELECT v.version, v.messages, v.model, v.params FROM prompt_labels l
JOIN prompt_versions v ON v.id = l.version_id JOIN prompts p ON p.id = l.prompt_id
WHERE p.team_id = $1 AND p.name = $2 AND l.label = $3
"""
FIND_BY_VERSION = """
SELECT v.version, v.messages, v.model, v.params FROM prompt_versions v
JOIN prompts p ON p.id = v.prompt_id
WHERE p.team_id = $1 AND p.name = $2 AND v.version = $3
"""


@dataclass(frozen=True, slots=True)
class PromptVersion:
    name: str
    version: int
    messages: tuple[dict[str, Any], ...]
    model: str | None
    params: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CachedPrompt:
    expires_at: float
    prompt_version: PromptVersion


class PromptRegistry:
    # Finds the prompt version a request asks for ("refund-agent", "refund-agent@staging",
    # "refund-agent@3"). Kept in memory and dropped whenever a label moves.
    def __init__(self, postgres_pool: asyncpg.Pool, cache_ttl_s: float) -> None:
        self._postgres_pool = postgres_pool
        self._cache_ttl_s = cache_ttl_s
        self._cached_prompts: dict[tuple[uuid.UUID, str], CachedPrompt] = {}
        # Bumped by forget_all, so a lookup that started before a promote is not cached.
        self._cache_generation = 0

    async def find(self, team_id: uuid.UUID, reference: str) -> PromptVersion:
        cache_key = (team_id, reference)
        cached_prompt = self._cached_prompts.get(cache_key)
        if cached_prompt is not None and cached_prompt.expires_at > time.monotonic():
            return cached_prompt.prompt_version
        generation_at_start = self._cache_generation
        prompt_version = await self._load(team_id, reference)
        if generation_at_start == self._cache_generation:
            if len(self._cached_prompts) >= MAX_CACHED_PROMPTS:
                self._cached_prompts.clear()
            self._cached_prompts[cache_key] = CachedPrompt(time.monotonic() + self._cache_ttl_s, prompt_version)
        return prompt_version

    def forget_all(self) -> None:
        self._cache_generation += 1
        self._cached_prompts.clear()

    async def _load(self, team_id: uuid.UUID, reference: str) -> PromptVersion:
        name, _, selector = reference.strip().partition("@")
        selector = selector or DEFAULT_LABEL
        if selector.isdigit():
            version_row = await self._postgres_pool.fetchrow(FIND_BY_VERSION, team_id, name, int(selector))
        else:
            version_row = await self._postgres_pool.fetchrow(FIND_BY_LABEL, team_id, name, selector)
        if version_row is None:
            raise GatewayError(404, "prompt_not_found", f"No prompt '{name}' with label or version '{selector}'")
        return PromptVersion(
            name=name,
            version=version_row["version"],
            messages=tuple(orjson.loads(version_row["messages"])),
            model=version_row["model"],
            params=orjson.loads(version_row["params"]),
        )
