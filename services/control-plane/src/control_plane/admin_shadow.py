import datetime
import uuid

import asyncpg
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from control_plane.admin_auth import AdminOnly
from control_plane.admin_metrics import MICRO_INR_PER_INR
from tomato_common.provider_catalog import get_provider_catalog

router = APIRouter(prefix="/api/admin/teams/{team_id}/shadow")

# A new shadow model starts fresh numbers; a new sample rate keeps them.
SAVE_SHADOW = """
INSERT INTO shadow_tests (team_id, model_id, sample_percent) VALUES ($1, $2, $3)
ON CONFLICT (team_id) DO UPDATE
SET sample_percent = EXCLUDED.sample_percent, model_id = EXCLUDED.model_id,
    started_at = CASE WHEN shadow_tests.model_id = EXCLUDED.model_id THEN shadow_tests.started_at ELSE now() END
"""
FIND_SHADOW = "SELECT model_id, sample_percent, started_at FROM shadow_tests WHERE team_id = $1"
DELETE_SHADOW = "DELETE FROM shadow_tests WHERE team_id = $1 RETURNING team_id"
# Both sides are measured on the same requests: each shadow result joins the real request's trace.
COMPARE = """
SELECT count(*) AS requests,
       count(*) FILTER (WHERE t.status = 'ok') AS main_ok,
       count(*) FILTER (WHERE s.succeeded) AS shadow_ok,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY t.latency_ms) FILTER (WHERE t.status = 'ok') AS main_p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY t.latency_ms) FILTER (WHERE t.status = 'ok') AS main_p95_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.latency_ms) FILTER (WHERE s.succeeded) AS shadow_p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY s.latency_ms) FILTER (WHERE s.succeeded) AS shadow_p95_ms,
       coalesce(sum(t.cost_micro_inr), 0) AS main_cost_micro_inr,
       coalesce(sum(s.cost_micro_inr), 0) AS shadow_cost_micro_inr,
       avg(s.agreement) AS agreement,
       avg(s.schema_ok::int) AS schema_pass_rate
FROM shadow_results s JOIN traces t ON t.request_id = s.request_id
WHERE s.team_id = $1 AND s.model_id = $2 AND s.created_at >= $3
"""


class ShadowInput(BaseModel):
    model_id: str
    sample_percent: int = Field(ge=1, le=100)

    @field_validator("model_id")
    @classmethod
    def known_model(cls, model_id: str) -> str:
        # The control plane holds no provider keys, so it checks the catalog; a gateway skips models it can't call.
        if model_id not in get_provider_catalog().models:
            raise ValueError(f"unknown model: {model_id}")
        return model_id


class SideStats(BaseModel):
    success_rate: float
    p50_ms: float | None
    p95_ms: float | None
    inr_per_request: float


class ShadowView(BaseModel):
    model_id: str
    sample_percent: int
    started_at: datetime.datetime
    requests: int
    main: SideStats | None
    shadow: SideStats | None
    # Share of answers that say the same thing (same tools called, or overlapping words); null until measured.
    agreement: float | None
    # Share of shadow answers passing the caller's JSON schema, for requests that had one.
    schema_pass_rate: float | None


def side_stats(compared: asyncpg.Record, side: str) -> SideStats:
    requests = compared["requests"]
    return SideStats(
        success_rate=compared[f"{side}_ok"] / requests,
        p50_ms=compared[f"{side}_p50_ms"],
        p95_ms=compared[f"{side}_p95_ms"],
        inr_per_request=int(compared[f"{side}_cost_micro_inr"]) / MICRO_INR_PER_INR / requests,
    )


@router.get("")
async def get_shadow(request: Request, _: AdminOnly, team_id: uuid.UUID) -> ShadowView | None:
    postgres_pool = request.app.state.connections.postgres_pool
    shadow_test = await postgres_pool.fetchrow(FIND_SHADOW, team_id)
    if shadow_test is None:
        return None
    compared = await postgres_pool.fetchrow(COMPARE, team_id, shadow_test["model_id"], shadow_test["started_at"])
    measured = compared["requests"] > 0
    return ShadowView(
        **dict(shadow_test),
        requests=compared["requests"],
        main=side_stats(compared, "main") if measured else None,
        shadow=side_stats(compared, "shadow") if measured else None,
        agreement=compared["agreement"],
        schema_pass_rate=float(compared["schema_pass_rate"]) if compared["schema_pass_rate"] is not None else None,
    )


@router.put("", status_code=204)
async def save_shadow(request: Request, _: AdminOnly, team_id: uuid.UUID, shadow_test: ShadowInput) -> None:
    try:
        await request.app.state.connections.postgres_pool.execute(
            SAVE_SHADOW, team_id, shadow_test.model_id, shadow_test.sample_percent
        )
    except asyncpg.ForeignKeyViolationError as error:
        raise HTTPException(404, "No such team") from error


@router.delete("", status_code=204)
async def stop_shadow(request: Request, _: AdminOnly, team_id: uuid.UUID) -> None:
    if await request.app.state.connections.postgres_pool.fetchval(DELETE_SHADOW, team_id) is None:
        raise HTTPException(404, "This team has no shadow test running")
