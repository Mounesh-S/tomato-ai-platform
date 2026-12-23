import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass

import asyncpg
import orjson

from gateway.errors import GatewayError, invalid_request
from gateway.routing.route_experiment import ExperimentArm, RouteExperiment
from gateway.routing.shadow_runner import ShadowTest
from tomato_common.api_keys import hash_api_key, key_from_authorization_header, looks_like_api_key

DEFAULT_ROUTE_NAME = "default"
MAX_CACHED_KEYS = 50_000
# Keys are random, so an unknown key stays unknown: remembering misses stops repeated bad keys
# from reaching Postgres. Short, so a key created a moment ago still works soon.
UNKNOWN_KEY_CACHE_TTL_S = 30.0
# Kept apart from real keys, so a flood of made-up keys can't push real teams out of memory.
MAX_UNKNOWN_KEYS = 4096

FIND_TEAM_BY_KEY_HASH = """
SELECT k.id AS api_key_id, k.rpm, t.id AS team_id, t.name AS team_name,
       t.token_budget, t.budget_paise, t.blocked_topics,
       COALESCE((SELECT json_agg(r) FROM routes r WHERE r.team_id = t.id), '[]') AS routes,
       (SELECT row_to_json(e) FROM route_experiments e WHERE e.team_id = t.id) AS experiment,
       (SELECT row_to_json(s) FROM shadow_tests s WHERE s.team_id = t.id) AS shadow_test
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
    cache_enabled: bool = False
    cache_threshold: float = 1.0
    cache_ttl_s: int = 0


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
    experiment: RouteExperiment | None = None
    shadow_test: ShadowTest | None = None

    def choose_route(self, route_name: str | None, subject: str) -> tuple[RoutePolicy, ExperimentArm | None]:
        # A route the client names wins; only unnamed traffic takes part in the A/B test.
        experiment = self.experiment
        if route_name is not None or experiment is None or experiment.variant_route not in self.routes:
            return self.route_named(route_name), None
        arm = experiment.arm_for(subject)
        return self.route_named(experiment.variant_route if arm is ExperimentArm.VARIANT else None), arm

    def route_named(self, route_name: str | None) -> RoutePolicy:
        route = self.routes.get(route_name or DEFAULT_ROUTE_NAME)
        if route is None:
            raise invalid_request(f"Team '{self.team_name}' has no route named '{route_name or DEFAULT_ROUTE_NAME}'")
        return route


@dataclass(frozen=True, slots=True)
class CachedLookup:
    expires_at: float
    team: TeamContext


def unauthorized(message: str) -> GatewayError:
    return GatewayError(401, "invalid_api_key", message, {"WWW-Authenticate": "Bearer"})


class TeamLookup:
    # Remembers each key's team in memory, so most requests never touch Postgres.
    def __init__(self, postgres_pool: asyncpg.Pool, default_rpm: int, cache_ttl_s: float) -> None:
        self._postgres_pool = postgres_pool
        self._default_rpm = default_rpm
        self._cache_ttl_s = cache_ttl_s
        self._cached_lookups: OrderedDict[bytes, CachedLookup] = OrderedDict()
        self._unknown_key_expiry: OrderedDict[bytes, float] = OrderedDict()
        # Bumped by forget_all, so a lookup that started before a config change is not cached.
        self._cache_generation = 0

    async def find_team_by_api_key(self, authorization_header: str | None) -> TeamContext:
        plain_key = key_from_authorization_header(authorization_header)
        if plain_key is None:
            raise unauthorized("Missing 'Authorization: Bearer <key>' header")
        if not looks_like_api_key(plain_key):
            raise unauthorized("Invalid or revoked API key")
        key_hash = hash_api_key(plain_key)
        now = time.monotonic()
        if self._unknown_key_expiry.get(key_hash, 0.0) > now:
            raise unauthorized("Invalid or revoked API key")
        cached_lookup = self._cached_lookups.get(key_hash)
        if cached_lookup is not None and cached_lookup.expires_at > now:
            self._cached_lookups.move_to_end(key_hash)
            return cached_lookup.team
        generation_at_start = self._cache_generation
        team_row = await self._postgres_pool.fetchrow(FIND_TEAM_BY_KEY_HASH, key_hash)
        team = self._team_from_row(team_row) if team_row else None
        if generation_at_start == self._cache_generation:
            self._remember(key_hash, team, now)
        if team is None:
            raise unauthorized("Invalid or revoked API key")
        return team

    def forget_all(self) -> None:
        self._cache_generation += 1
        self._cached_lookups.clear()
        self._unknown_key_expiry.clear()

    def _remember(self, key_hash: bytes, team: TeamContext | None, now: float) -> None:
        if team is None:
            remember_until(self._unknown_key_expiry, key_hash, now + UNKNOWN_KEY_CACHE_TTL_S, MAX_UNKNOWN_KEYS)
        else:
            remember_until(self._cached_lookups, key_hash, CachedLookup(now + self._cache_ttl_s, team), MAX_CACHED_KEYS)

    def _team_from_row(self, team_row: asyncpg.Record) -> TeamContext:
        routes = {
            route["name"]: RoutePolicy(
                name=route["name"],
                strategy=route["strategy"],
                candidate_models=tuple(route["candidates"]),
                timeout_s=route["timeout_ms"] / 1000,
                max_retries=route["max_retries"],
                cache_enabled=route["cache_enabled"],
                cache_threshold=route["cache_threshold"],
                cache_ttl_s=route["cache_ttl_s"],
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
            experiment=experiment_from(team_row["experiment"]),
            shadow_test=shadow_test_from(team_row["shadow_test"]),
        )


def experiment_from(experiment_json: str | None) -> RouteExperiment | None:
    if experiment_json is None:
        return None
    experiment = orjson.loads(experiment_json)
    return RouteExperiment(experiment["variant_route"], experiment["variant_percent"], experiment["started_at"])


def shadow_test_from(shadow_json: str | None) -> ShadowTest | None:
    if shadow_json is None:
        return None
    shadow_test = orjson.loads(shadow_json)
    return ShadowTest(shadow_test["model_id"], shadow_test["sample_percent"])


def remember_until[Value](entries: OrderedDict[bytes, Value], key: bytes, value: Value, max_entries: int) -> None:
    # Newest last; the oldest entry goes once the map is full.
    entries[key] = value
    entries.move_to_end(key)
    if len(entries) > max_entries:
        entries.popitem(last=False)
