import datetime
import uuid
from dataclasses import dataclass

import asyncpg

from tomato_common.api_keys import IssuedKey, generate_api_key, issue_api_key
from tomato_common.settings import Settings

UPDATE_TEAM_LIMITS = """
UPDATE teams SET budget_paise = $2, token_budget = $3, blocked_topics = $4 WHERE id = $1 RETURNING id
"""
DEFAULT_ROUTE_NAME = "default"
# Creates the route or replaces its settings; nothing is written for a team that does not exist.
SAVE_ROUTE = """
INSERT INTO routes (team_id, name, strategy, candidates, timeout_ms, max_retries, cache_enabled, cache_threshold,
                    cache_ttl_s)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9 WHERE EXISTS (SELECT 1 FROM teams WHERE id = $1)
ON CONFLICT (team_id, name) DO UPDATE
SET strategy = EXCLUDED.strategy, candidates = EXCLUDED.candidates, timeout_ms = EXCLUDED.timeout_ms,
    max_retries = EXCLUDED.max_retries, cache_enabled = EXCLUDED.cache_enabled,
    cache_threshold = EXCLUDED.cache_threshold, cache_ttl_s = EXCLUDED.cache_ttl_s, updated_at = now()
RETURNING id
"""
LIST_ROUTES = """
SELECT name, strategy, candidates, timeout_ms, max_retries, cache_enabled, cache_threshold, cache_ttl_s
FROM routes WHERE team_id = $1 ORDER BY name <> 'default', name
"""
DELETE_ROUTE = "DELETE FROM routes WHERE team_id = $1 AND name = $2 AND name <> 'default' RETURNING id"
LIST_TEAM_KEYS = """
SELECT id, prefix, rpm, created_at, revoked_at FROM api_keys WHERE team_id = $1 ORDER BY created_at DESC LIMIT 200
"""
REVOKE_TEAM_KEY = """
UPDATE api_keys SET revoked_at = now() WHERE id = $1 AND team_id = $2 AND revoked_at IS NULL RETURNING id
"""


@dataclass(frozen=True, slots=True)
class RouteSettings:
    strategy: str
    timeout_ms: int
    max_retries: int
    cache_enabled: bool
    cache_threshold: float
    cache_ttl_s: int
    candidates: tuple[str, ...] = ()

    @classmethod
    def from_settings(cls, settings: Settings) -> "RouteSettings":
        return cls(
            strategy=settings.default_route_strategy,
            timeout_ms=settings.default_route_timeout_ms,
            max_retries=settings.default_route_max_retries,
            cache_enabled=True,
            cache_threshold=settings.default_cache_threshold,
            cache_ttl_s=settings.default_cache_ttl_s,
        )


@dataclass(frozen=True, slots=True)
class TeamLimits:
    budget_paise: int | None
    token_budget: int | None
    blocked_topics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TeamKey:
    key_id: uuid.UUID
    prefix: str
    rpm: int | None
    created_at: datetime.datetime
    revoked_at: datetime.datetime | None


@dataclass(frozen=True, slots=True)
class NewTeam:
    name: str
    rpm: int
    default_route: RouteSettings
    token_budget: int | None = None
    budget_paise: int | None = None
    blocked_topics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CreatedTeam:
    team_id: uuid.UUID
    plain_api_key: str


class TeamStore:
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def create_team(self, new_team: NewTeam) -> CreatedTeam:
        api_key = generate_api_key()
        route = new_team.default_route
        async with self._postgres_pool.acquire() as connection, connection.transaction():
            team_id: uuid.UUID = await connection.fetchval(
                """
                INSERT INTO teams (name, token_budget, budget_paise, blocked_topics)
                VALUES ($1, $2, $3, $4) RETURNING id
                """,
                new_team.name,
                new_team.token_budget,
                new_team.budget_paise,
                list(new_team.blocked_topics),
            )
            await connection.execute(
                "INSERT INTO api_keys (team_id, key_hash, prefix, rpm) VALUES ($1, $2, $3, $4)",
                team_id,
                api_key.key_hash,
                api_key.display_prefix,
                new_team.rpm,
            )
            await connection.execute(
                """
                INSERT INTO routes (team_id, name, strategy, timeout_ms, max_retries,
                                    cache_enabled, cache_threshold, cache_ttl_s, candidates)
                VALUES ($1, 'default', $2, $3, $4, $5, $6, $7, $8)
                """,
                team_id,
                route.strategy,
                route.timeout_ms,
                route.max_retries,
                route.cache_enabled,
                route.cache_threshold,
                route.cache_ttl_s,
                list(route.candidates),
            )
        return CreatedTeam(team_id=team_id, plain_api_key=api_key.plain_key)

    async def update_limits(self, team_id: uuid.UUID, limits: TeamLimits) -> bool:
        updated = await self._postgres_pool.fetchval(
            UPDATE_TEAM_LIMITS, team_id, limits.budget_paise, limits.token_budget, list(limits.blocked_topics)
        )
        return updated is not None

    async def save_route(self, team_id: uuid.UUID, route_name: str, route: RouteSettings) -> bool:
        updated = await self._postgres_pool.fetchval(
            SAVE_ROUTE,
            team_id,
            route_name,
            route.strategy,
            list(route.candidates),
            route.timeout_ms,
            route.max_retries,
            route.cache_enabled,
            route.cache_threshold,
            route.cache_ttl_s,
        )
        return updated is not None

    async def list_routes(self, team_id: uuid.UUID) -> dict[str, RouteSettings]:
        route_rows = await self._postgres_pool.fetch(LIST_ROUTES, team_id)
        return {
            route_row["name"]: RouteSettings(
                strategy=route_row["strategy"],
                timeout_ms=route_row["timeout_ms"],
                max_retries=route_row["max_retries"],
                cache_enabled=route_row["cache_enabled"],
                cache_threshold=route_row["cache_threshold"],
                cache_ttl_s=route_row["cache_ttl_s"],
                candidates=tuple(route_row["candidates"]),
            )
            for route_row in route_rows
        }

    async def delete_route(self, team_id: uuid.UUID, route_name: str) -> bool:
        return await self._postgres_pool.fetchval(DELETE_ROUTE, team_id, route_name) is not None

    async def list_keys(self, team_id: uuid.UUID) -> list[TeamKey]:
        key_rows = await self._postgres_pool.fetch(LIST_TEAM_KEYS, team_id)
        return [
            TeamKey(key_row["id"], key_row["prefix"], key_row["rpm"], key_row["created_at"], key_row["revoked_at"])
            for key_row in key_rows
        ]

    async def add_key(self, team_id: uuid.UUID, rpm: int) -> IssuedKey:
        return await issue_api_key(self._postgres_pool, team_id, rpm)

    async def revoke_key(self, team_id: uuid.UUID, key_id: uuid.UUID) -> bool:
        return await self._postgres_pool.fetchval(REVOKE_TEAM_KEY, key_id, team_id) is not None
