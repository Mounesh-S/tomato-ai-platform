import uuid
from dataclasses import dataclass

import asyncpg
import orjson

from gateway.errors import GatewayError, invalid_request
from tomato_common.api_keys import hash_api_key

DEFAULT_ROUTE_NAME = "default"

FIND_TEAM_BY_KEY_HASH = """
SELECT k.id AS api_key_id, k.rpm, t.id AS team_id, t.name AS team_name,
       t.token_budget, t.budget_paise, t.blocked_topics,
       COALESCE((SELECT json_agg(r) FROM routes r WHERE r.team_id = t.id), '[]') AS routes
FROM api_keys k JOIN teams t ON t.id = k.team_id
WHERE k.key_hash = $1 AND k.revoked_at IS NULL
"""


@dataclass(frozen=True, slots=True)
class RoutePolicy:
    name: str
    strategy: str
    candidate_models: tuple[str, ...]
    timeout_s: float
    max_retries: int


@dataclass(frozen=True, slots=True)
class TeamContext:
    team_id: uuid.UUID
    team_name: str
    api_key_id: uuid.UUID
    rpm: int
    token_budget: int | None
    budget_paise: int | None
    blocked_topics: tuple[str, ...]
    routes: dict[str, RoutePolicy]

    def route_named(self, route_name: str | None) -> RoutePolicy:
        route = self.routes.get(route_name or DEFAULT_ROUTE_NAME)
        if route is None:
            raise invalid_request(f"Team '{self.team_name}' has no route named '{route_name or DEFAULT_ROUTE_NAME}'")
        return route


def unauthorized(message: str) -> GatewayError:
    return GatewayError(401, "invalid_api_key", message, {"WWW-Authenticate": "Bearer"})


class TeamLookup:
    def __init__(self, postgres_pool: asyncpg.Pool, default_rpm: int) -> None:
        self._postgres_pool = postgres_pool
        self._default_rpm = default_rpm

    async def find_team_by_api_key(self, authorization_header: str | None) -> TeamContext:
        scheme, _, plain_key = (authorization_header or "").partition(" ")
        if scheme.lower() != "bearer" or not plain_key.strip():
            raise unauthorized("Missing 'Authorization: Bearer <key>' header")
        team_row = await self._postgres_pool.fetchrow(FIND_TEAM_BY_KEY_HASH, hash_api_key(plain_key.strip()))
        if team_row is None:
            raise unauthorized("Invalid or revoked API key")
        return self._team_from_row(team_row)

    def _team_from_row(self, team_row: asyncpg.Record) -> TeamContext:
        routes = {
            route["name"]: RoutePolicy(
                name=route["name"],
                strategy=route["strategy"],
                candidate_models=tuple(route["candidates"]),
                timeout_s=route["timeout_ms"] / 1000,
                max_retries=route["max_retries"],
            )
            for route in orjson.loads(team_row["routes"])
        }
        return TeamContext(
            team_id=team_row["team_id"],
            team_name=team_row["team_name"],
            api_key_id=team_row["api_key_id"],
            rpm=team_row["rpm"] or self._default_rpm,
            token_budget=team_row["token_budget"],
            budget_paise=team_row["budget_paise"],
            blocked_topics=tuple(team_row["blocked_topics"]),
            routes=routes,
        )
