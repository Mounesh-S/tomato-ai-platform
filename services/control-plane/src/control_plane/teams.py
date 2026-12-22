import uuid
from dataclasses import dataclass

import asyncpg

from tomato_common.api_keys import generate_api_key


@dataclass(frozen=True, slots=True)
class DefaultRoute:
    strategy: str
    timeout_ms: int
    max_retries: int
    cache_enabled: bool
    cache_threshold: float
    cache_ttl_s: int


@dataclass(frozen=True, slots=True)
class NewTeam:
    name: str
    rpm: int
    default_route: DefaultRoute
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
                                    cache_enabled, cache_threshold, cache_ttl_s)
                VALUES ($1, 'default', $2, $3, $4, $5, $6, $7)
                """,
                team_id,
                route.strategy,
                route.timeout_ms,
                route.max_retries,
                route.cache_enabled,
                route.cache_threshold,
                route.cache_ttl_s,
            )
        return CreatedTeam(team_id=team_id, plain_api_key=api_key.plain_key)
