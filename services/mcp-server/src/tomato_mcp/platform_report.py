from typing import Any

import asyncpg

from tomato_common.metrics_queries import MODEL_ATTEMPTS

MICRO_INR_PER_INR = 1_000_000
MAX_ROWS = 50

LIST_TEAMS = """
SELECT t.name, t.budget_paise, t.token_budget, t.created_at, coalesce(sum(u.cost_micro_inr), 0) AS month_micro_inr
FROM teams t LEFT JOIN usage_ledger u ON u.team_id = t.id AND u.created_at >= date_trunc('month', now())
GROUP BY t.id ORDER BY month_micro_inr DESC, t.name LIMIT 300
"""
TOP_SPENDERS = """
SELECT t.name, sum(u.cost_micro_inr) AS micro_inr, count(*) AS requests,
       sum(u.prompt_tokens + u.completion_tokens) AS tokens
FROM usage_ledger u JOIN teams t ON t.id = u.team_id
WHERE u.created_at >= now() - make_interval(hours => $1)
GROUP BY t.name ORDER BY micro_inr DESC LIMIT $2
"""
FIND_TEAM = "SELECT id, name, budget_paise, token_budget FROM teams WHERE lower(name) = lower($1)"
TEAM_TRAFFIC = """
SELECT count(*) AS requests,
       count(*) FILTER (WHERE status = 'error' AND http_status >= 500) AS errors,
       count(*) FILTER (WHERE status = 'error' AND http_status < 500) AS rejected,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p95_ms,
       coalesce(sum(cost_micro_inr), 0) AS micro_inr,
       count(*) FILTER (WHERE used_fallback) AS fallbacks,
       count(*) FILTER (WHERE cache_result IS NOT NULL) AS cacheable,
       count(*) FILTER (WHERE cache_result IN ('exact_hit', 'semantic_hit')) AS cache_hits
FROM traces WHERE team_id = $1 AND started_at >= now() - make_interval(hours => $2)
"""
TEAM_MODELS = """
SELECT model_id, count(*) AS requests FROM traces
WHERE team_id = $1 AND started_at >= now() - make_interval(hours => $2) AND model_id IS NOT NULL
GROUP BY 1 ORDER BY 2 DESC LIMIT 5
"""
RECENT_ERRORS = """
SELECT tr.started_at, t.name AS team, tr.model_id, tr.http_status, tr.error_type, tr.error_message
FROM traces tr JOIN teams t ON t.id = tr.team_id
WHERE tr.status = 'error' AND ($1::uuid IS NULL OR tr.team_id = $1)
ORDER BY tr.started_at DESC LIMIT $2
"""
CACHE_BY_TEAM = """
SELECT t.name, count(*) AS cacheable,
       count(*) FILTER (WHERE tr.cache_result = 'exact_hit') AS exact_hits,
       count(*) FILTER (WHERE tr.cache_result = 'semantic_hit') AS semantic_hits
FROM traces tr JOIN teams t ON t.id = tr.team_id
WHERE tr.cache_result IS NOT NULL AND tr.started_at >= now() - make_interval(hours => $1)
GROUP BY t.name ORDER BY cacheable DESC LIMIT $2
"""
EXPERIMENT_ARMS = """
SELECT tr.experiment_arm AS arm, min(tr.route_name) AS route, count(*) AS requests,
       count(*) FILTER (WHERE tr.status = 'error' AND tr.http_status >= 500) AS errors,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY tr.latency_ms) FILTER (WHERE tr.status = 'ok') AS p95_ms,
       coalesce(sum(tr.cost_micro_inr), 0) AS micro_inr
FROM traces tr JOIN route_experiments e ON e.team_id = tr.team_id
WHERE tr.team_id = $1 AND tr.started_at >= e.started_at AND tr.experiment_arm IS NOT NULL
GROUP BY 1 ORDER BY 1
"""
SHADOW_SUMMARY = """
SELECT st.model_id, st.sample_percent, count(r.id) AS requests,
       count(r.id) FILTER (WHERE r.succeeded) AS succeeded,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY r.latency_ms) FILTER (WHERE r.succeeded) AS p95_ms,
       avg(r.agreement) AS agreement, coalesce(sum(r.cost_micro_inr), 0) AS micro_inr
FROM shadow_tests st
LEFT JOIN shadow_results r ON r.team_id = st.team_id AND r.model_id = st.model_id AND r.created_at >= st.started_at
WHERE st.team_id = $1 GROUP BY st.model_id, st.sample_percent
"""


class UnknownTeamError(ValueError):
    """No team has the name a tool was asked about."""


def rupees(micro_inr: int | None) -> float:
    return round(int(micro_inr or 0) / MICRO_INR_PER_INR, 4)


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def rounded_ms(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def bounded(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class PlatformReport:
    # Answers the MCP tools' questions with fixed, parameterised queries over a read-only connection.
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def list_teams(self) -> list[dict[str, Any]]:
        return [
            {
                "team": row["name"],
                "spent_this_month_inr": rupees(row["month_micro_inr"]),
                "monthly_budget_inr": row["budget_paise"] / 100 if row["budget_paise"] is not None else None,
                "monthly_token_budget": row["token_budget"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in await self._postgres_pool.fetch(LIST_TEAMS)
        ]

    async def top_spending_teams(self, hours: int, limit: int) -> list[dict[str, Any]]:
        rows = await self._postgres_pool.fetch(TOP_SPENDERS, bounded(hours, 1, 24 * 90), bounded(limit, 1, MAX_ROWS))
        return [
            {
                "team": row["name"],
                "spent_inr": rupees(row["micro_inr"]),
                "requests": row["requests"],
                "tokens": row["tokens"],
            }
            for row in rows
        ]

    async def team_overview(self, team_name: str, hours: int) -> dict[str, Any]:
        team = await self._team(team_name)
        hours = bounded(hours, 1, 24 * 90)
        # An aggregate without GROUP BY always returns exactly one row.
        (traffic,) = await self._postgres_pool.fetch(TEAM_TRAFFIC, team["id"], hours)
        models = await self._postgres_pool.fetch(TEAM_MODELS, team["id"], hours)
        requests = traffic["requests"]
        return {
            "team": team["name"],
            "hours": hours,
            "requests": requests,
            "error_rate": share(traffic["errors"], requests),
            "rejected_rate": share(traffic["rejected"], requests),
            "p50_ms": rounded_ms(traffic["p50_ms"]),
            "p95_ms": rounded_ms(traffic["p95_ms"]),
            "spent_inr": rupees(traffic["micro_inr"]),
            "fallback_rate": share(traffic["fallbacks"], requests),
            "cache_hit_rate": share(traffic["cache_hits"], traffic["cacheable"]),
            "models": {row["model_id"]: row["requests"] for row in models},
        }

    async def model_health(self, hours: int) -> list[dict[str, Any]]:
        rows = await self._postgres_pool.fetch(MODEL_ATTEMPTS, bounded(hours, 1, 24 * 90) * 60)
        return sorted(
            (
                {
                    "model": row["model_id"],
                    "attempts": row["attempts"],
                    "success_rate": share(row["succeeded"], row["attempts"]),
                    "failed": row["failed"],
                    "skipped_by_breaker": row["skipped"],
                    "p50_ms": rounded_ms(row["p50_ms"]),
                    "p95_ms": rounded_ms(row["p95_ms"]),
                }
                for row in rows
            ),
            key=lambda model: model["attempts"],
            reverse=True,
        )

    async def recent_errors(self, team_name: str | None, limit: int) -> list[dict[str, Any]]:
        team_id = (await self._team(team_name))["id"] if team_name else None
        rows = await self._postgres_pool.fetch(RECENT_ERRORS, team_id, bounded(limit, 1, MAX_ROWS))
        return [
            {
                "at": row["started_at"].isoformat(),
                "team": row["team"],
                "model": row["model_id"],
                "http_status": row["http_status"],
                "error_type": row["error_type"],
                "message": row["error_message"],
            }
            for row in rows
        ]

    async def cache_stats(self, hours: int, limit: int) -> list[dict[str, Any]]:
        rows = await self._postgres_pool.fetch(CACHE_BY_TEAM, bounded(hours, 1, 24 * 90), bounded(limit, 1, MAX_ROWS))
        return [
            {
                "team": row["name"],
                "cacheable_requests": row["cacheable"],
                "hit_rate": share(row["exact_hits"] + row["semantic_hits"], row["cacheable"]),
                "exact_hits": row["exact_hits"],
                "semantic_hits": row["semantic_hits"],
            }
            for row in rows
        ]

    async def experiments(self, team_name: str) -> dict[str, Any]:
        team = await self._team(team_name)
        arms = await self._postgres_pool.fetch(EXPERIMENT_ARMS, team["id"])
        shadow = await self._postgres_pool.fetchrow(SHADOW_SUMMARY, team["id"])
        return {
            "team": team["name"],
            "ab_test": [
                {
                    "side": "B" if row["arm"] == "variant" else "A",
                    "route": row["route"],
                    "requests": row["requests"],
                    "error_rate": share(row["errors"], row["requests"]),
                    "p95_ms": rounded_ms(row["p95_ms"]),
                    "inr_per_request": round(rupees(row["micro_inr"]) / row["requests"], 6),
                }
                for row in arms
            ],
            "shadow_test": None
            if shadow is None
            else {
                "model": shadow["model_id"],
                "sample_percent": shadow["sample_percent"],
                "requests": shadow["requests"],
                "success_rate": share(shadow["succeeded"], shadow["requests"]),
                "p95_ms": rounded_ms(shadow["p95_ms"]),
                "agreement": round(shadow["agreement"], 3) if shadow["agreement"] is not None else None,
                "spent_inr": rupees(shadow["micro_inr"]),
            },
        }

    async def _team(self, team_name: str) -> asyncpg.Record:
        team = await self._postgres_pool.fetchrow(FIND_TEAM, team_name.strip())
        if team is None:
            raise UnknownTeamError(f"No team named {team_name!r}; list_teams shows every name")
        return team
