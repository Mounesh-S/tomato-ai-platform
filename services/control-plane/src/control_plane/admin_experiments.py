import datetime
import uuid

import asyncpg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from control_plane.admin_auth import AdminOnly
from control_plane.admin_metrics import MICRO_INR_PER_INR
from control_plane.teams import DEFAULT_ROUTE_NAME

router = APIRouter(prefix="/api/admin/teams/{team_id}/experiment")

# A new variant route starts a new test (fresh users, fresh numbers); a new percentage keeps both.
SAVE_EXPERIMENT = """
INSERT INTO route_experiments (team_id, variant_route, variant_percent) VALUES ($1, $2, $3)
ON CONFLICT (team_id) DO UPDATE
SET variant_percent = EXCLUDED.variant_percent, variant_route = EXCLUDED.variant_route,
    started_at = CASE WHEN route_experiments.variant_route = EXCLUDED.variant_route
                      THEN route_experiments.started_at ELSE now() END
"""
FIND_EXPERIMENT = "SELECT variant_route, variant_percent, started_at FROM route_experiments WHERE team_id = $1"
DELETE_EXPERIMENT = "DELETE FROM route_experiments WHERE team_id = $1 RETURNING variant_route"
# Same definitions as the dashboard: errors are 5xx, latency counts successful answers.
COMPARE_ARMS = """
SELECT experiment_arm AS arm, min(route_name) AS route_name, count(*) AS requests,
       count(*) FILTER (WHERE status = 'error' AND http_status >= 500) AS errors,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p95_ms,
       coalesce(sum(cost_micro_inr), 0) AS cost_micro_inr,
       count(*) FILTER (WHERE used_fallback) AS fallbacks,
       count(*) FILTER (WHERE cache_result IN ('exact_hit', 'semantic_hit')) AS cache_hits
FROM traces
WHERE team_id = $1 AND started_at >= $2 AND experiment_arm IS NOT NULL
GROUP BY experiment_arm ORDER BY experiment_arm
"""
COPY_VARIANT_TO_DEFAULT = """
UPDATE routes AS d
SET strategy = v.strategy, candidates = v.candidates, timeout_ms = v.timeout_ms, max_retries = v.max_retries,
    cache_enabled = v.cache_enabled, cache_threshold = v.cache_threshold, cache_ttl_s = v.cache_ttl_s,
    updated_at = now()
FROM routes AS v
WHERE d.team_id = $1 AND d.name = 'default' AND v.team_id = $1 AND v.name = $2
"""


class ExperimentInput(BaseModel):
    variant_route: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    variant_percent: int = Field(ge=1, le=99)


class ArmStats(BaseModel):
    arm: str
    route_name: str
    requests: int
    error_rate: float
    p50_ms: float | None
    p95_ms: float | None
    inr_per_request: float
    fallback_rate: float
    cache_hit_rate: float


class ExperimentView(BaseModel):
    variant_route: str
    variant_percent: int
    started_at: datetime.datetime
    arms: list[ArmStats]


def arm_stats(arm_row: asyncpg.Record) -> ArmStats:
    requests = arm_row["requests"]
    return ArmStats(
        arm=arm_row["arm"],
        route_name=arm_row["route_name"],
        requests=requests,
        error_rate=arm_row["errors"] / requests,
        p50_ms=arm_row["p50_ms"],
        p95_ms=arm_row["p95_ms"],
        inr_per_request=int(arm_row["cost_micro_inr"]) / MICRO_INR_PER_INR / requests,
        fallback_rate=arm_row["fallbacks"] / requests,
        cache_hit_rate=arm_row["cache_hits"] / requests,
    )


@router.get("")
async def get_experiment(request: Request, _: AdminOnly, team_id: uuid.UUID) -> ExperimentView | None:
    postgres_pool = request.app.state.connections.postgres_pool
    experiment = await postgres_pool.fetchrow(FIND_EXPERIMENT, team_id)
    if experiment is None:
        return None
    arm_rows = await postgres_pool.fetch(COMPARE_ARMS, team_id, experiment["started_at"])
    return ExperimentView(**dict(experiment), arms=[arm_stats(arm_row) for arm_row in arm_rows])


@router.put("", status_code=204)
async def save_experiment(request: Request, _: AdminOnly, team_id: uuid.UUID, experiment: ExperimentInput) -> None:
    if experiment.variant_route == DEFAULT_ROUTE_NAME:
        raise HTTPException(422, "The variant must be another route than default")
    try:
        await request.app.state.connections.postgres_pool.execute(
            SAVE_EXPERIMENT, team_id, experiment.variant_route, experiment.variant_percent
        )
    except asyncpg.ForeignKeyViolationError as error:
        raise HTTPException(404, "No such team, or the team has no route with that name") from error


@router.delete("", status_code=204)
async def stop_experiment(request: Request, _: AdminOnly, team_id: uuid.UUID) -> None:
    if await request.app.state.connections.postgres_pool.fetchval(DELETE_EXPERIMENT, team_id) is None:
        raise HTTPException(404, "This team has no A/B test running")


@router.post("/promote", status_code=204)
async def promote_variant(request: Request, _: AdminOnly, team_id: uuid.UUID) -> None:
    # The winner's settings become the default for everyone, and the test ends; one transaction, one reload.
    async with request.app.state.connections.postgres_pool.acquire() as connection, connection.transaction():
        variant_route: str | None = await connection.fetchval(DELETE_EXPERIMENT, team_id)
        if variant_route is None:
            raise HTTPException(404, "This team has no A/B test running")
        await connection.execute(COPY_VARIANT_TO_DEFAULT, team_id, variant_route)
