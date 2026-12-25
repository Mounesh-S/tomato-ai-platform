import datetime
import uuid
from typing import Annotated, Any

import orjson
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from control_plane.admin_auth import AdminOnly
from tomato_common.metrics_queries import MODEL_ATTEMPTS
from tomato_common.provider_catalog import get_provider_catalog
from tomato_common.routing_names import breaker_state_key, platform_spend_key, utc_day
from tomato_common.settings import get_settings

router = APIRouter(prefix="/api/admin")

WindowMinutes = Annotated[int, Query(ge=5, le=43_200)]
CHART_POINTS = 48
MICRO_INR_PER_INR = 1_000_000

# "Errors" are failures on our side or the providers' (5xx); "rejected" are the caller's (limits, guardrails).
OVERVIEW = """
SELECT count(*) AS requests,
       count(*) FILTER (WHERE status = 'error' AND http_status >= 500) AS errors,
       count(*) FILTER (WHERE status = 'error' AND http_status < 500) AS rejected,
       count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p95_ms,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY gateway_overhead_ms) AS overhead_p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY gateway_overhead_ms) AS overhead_p95_ms,
       coalesce(sum(cost_micro_inr), 0) AS cost_micro_inr,
       coalesce(sum(prompt_tokens + completion_tokens), 0) AS tokens,
       count(*) FILTER (WHERE used_fallback) AS fallbacks,
       count(*) FILTER (WHERE cache_result IS NOT NULL) AS cacheable,
       count(*) FILTER (WHERE cache_result IN ('exact_hit', 'semantic_hit')) AS cache_hits,
       count(DISTINCT team_id) AS active_teams
FROM traces WHERE started_at >= now() - make_interval(mins => $1) AND ($2::uuid IS NULL OR team_id = $2)
"""
# Every bucket is listed, empty ones as zero, so charts show quiet periods instead of skipping them.
TIME_SERIES = """
WITH buckets AS (
    SELECT generate_series(
        date_bin(make_interval(secs => $2), now() - make_interval(mins => $1), timestamptz '2000-01-01'),
        now(), make_interval(secs => $2)) AS bucket
), stats AS (
    SELECT date_bin(make_interval(secs => $2), started_at, timestamptz '2000-01-01') AS bucket,
           count(*) AS requests,
           count(*) FILTER (WHERE status = 'error' AND http_status >= 500) AS errors,
           count(*) FILTER (WHERE status = 'error' AND http_status < 500) AS rejected,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p95_ms,
           sum(cost_micro_inr) AS cost_micro_inr
    FROM traces WHERE started_at >= now() - make_interval(mins => $1) AND ($3::uuid IS NULL OR team_id = $3) GROUP BY 1
)
SELECT b.bucket, coalesce(s.requests, 0) AS requests, coalesce(s.errors, 0) AS errors,
       coalesce(s.rejected, 0) AS rejected, s.p95_ms, coalesce(s.cost_micro_inr, 0) AS cost_micro_inr
FROM buckets b LEFT JOIN stats s USING (bucket) ORDER BY b.bucket
"""
TEAMS = """
WITH window_stats AS (
    SELECT team_id, count(*) AS requests,
           count(*) FILTER (WHERE status = 'error' AND http_status >= 500) AS errors,
           count(*) FILTER (WHERE status = 'error' AND http_status < 500) AS rejected,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE status = 'ok') AS p95_ms,
           coalesce(sum(cost_micro_inr), 0) AS cost_micro_inr
    FROM traces WHERE started_at >= now() - make_interval(mins => $1) GROUP BY team_id
), month_spend AS (
    SELECT team_id, sum(cost_micro_inr) AS cost_micro_inr, sum(prompt_tokens + completion_tokens) AS tokens
    FROM usage_ledger WHERE created_at >= date_trunc('month', now()) GROUP BY team_id
), key_counts AS (
    SELECT team_id, count(*) FILTER (WHERE revoked_at IS NULL) AS active_keys FROM api_keys GROUP BY team_id
)
SELECT t.id, t.name, t.created_at, t.budget_paise, t.token_budget, t.blocked_topics,
       coalesce(w.requests, 0) AS requests, coalesce(w.errors, 0) AS errors, coalesce(w.rejected, 0) AS rejected,
       w.p95_ms, coalesce(w.cost_micro_inr, 0) AS window_cost_micro_inr,
       coalesce(m.cost_micro_inr, 0) AS month_cost_micro_inr, coalesce(m.tokens, 0) AS month_tokens,
       coalesce(k.active_keys, 0) AS active_keys,
       r.strategy, r.candidates, r.timeout_ms, r.max_retries, r.cache_enabled, r.cache_threshold, r.cache_ttl_s
FROM teams t
LEFT JOIN window_stats w ON w.team_id = t.id
LEFT JOIN month_spend m ON m.team_id = t.id
LEFT JOIN key_counts k ON k.team_id = t.id
LEFT JOIN routes r ON r.team_id = t.id AND r.name = 'default'
WHERE $2::text IS NULL OR t.name ILIKE '%' || $2 || '%'
ORDER BY coalesce(w.requests, 0) DESC, t.created_at DESC
LIMIT 300
"""
MODEL_SPEND = """
SELECT model_id, coalesce(sum(cost_micro_inr), 0) AS cost_micro_inr FROM traces
WHERE started_at >= now() - make_interval(mins => $1) AND model_id IS NOT NULL GROUP BY 1
"""
TRACE_COLUMNS = """
t.request_id, t.started_at, t.team_id, tm.name AS team_name, t.session_id, t.requested_model, t.provider,
t.model_id, t.stream, t.status, t.http_status, t.error_type, t.used_fallback, t.prompt_tokens,
t.completion_tokens, t.cost_micro_inr, t.latency_ms, t.first_token_ms, t.gateway_overhead_ms, t.cache_result,
t.prompt_name, t.prompt_version, t.pii_redacted_count, t.json_repair_used, t.id
"""
# Newest first, paged by (started_at, id) so a page never repeats or skips rows while new ones arrive.
TRACE_LIST = f"""
SELECT {TRACE_COLUMNS}
FROM traces t JOIN teams tm ON tm.id = t.team_id
WHERE ($1::uuid IS NULL OR t.team_id = $1)
  AND ($2::text IS NULL OR t.session_id = $2)
  AND ($3::text IS NULL OR t.status = $3)
  AND ($4::text IS NULL OR t.model_id = $4)
  AND ($5::timestamptz IS NULL OR (t.started_at, t.id) < ($5, $6))
ORDER BY t.started_at DESC, t.id DESC
LIMIT $7
"""  # noqa: S608 - only the constant column list is joined in
TRACE_DETAIL = f"""
SELECT {TRACE_COLUMNS}, t.error_message, t.attempts, t.route_name, t.experiment_arm, t.strategy,
       t.usage_estimated, t.api_key_id
FROM traces t JOIN teams tm ON tm.id = t.team_id WHERE t.request_id = $1
"""  # noqa: S608 - only the constant column list is joined in


class Overview(BaseModel):
    window_minutes: int
    requests: int
    errors: int
    rejected: int
    cancelled: int
    error_rate: float
    p50_ms: float | None
    p95_ms: float | None
    overhead_p50_ms: float | None
    overhead_p95_ms: float | None
    spend_inr: float
    tokens: int
    fallback_rate: float
    cache_hit_rate: float
    active_teams: int
    series: list[dict[str, Any]]


class TeamRow(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime.datetime
    budget_inr: float | None
    token_budget: int | None
    blocked_topics: list[str]
    requests: int
    errors: int
    rejected: int
    error_rate: float
    p95_ms: float | None
    window_spend_inr: float
    month_spend_inr: float
    month_tokens: int
    active_keys: int
    route: dict[str, Any] | None


class ModelRow(BaseModel):
    id: str
    provider: str
    quality_score: int
    input_usd_per_million: float
    output_usd_per_million: float
    blended_usd_per_million: float
    breaker: str
    attempts: int
    succeeded: int
    failed: int
    skipped: int
    success_rate: float | None
    p50_ms: float | None
    p95_ms: float | None
    spend_inr: float


class PlatformSpend(BaseModel):
    daily_budget_inr: float
    spent_today_inr: float


class TracePage(BaseModel):
    traces: list[dict[str, Any]]
    next_cursor: str | None


def share(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def rupees(micro_inr: int) -> float:
    # Postgres sums come back as Decimal; JSON wants a plain number.
    return round(int(micro_inr) / MICRO_INR_PER_INR, 4)


def trace_view(trace_row: Any) -> dict[str, Any]:  # noqa: ANN401 - an asyncpg Record
    view = dict(trace_row)
    view.pop("id", None)
    view["cost_inr"] = rupees(view.pop("cost_micro_inr") or 0)
    if isinstance(view.get("attempts"), str):
        view["attempts"] = orjson.loads(view["attempts"])
    return view


@router.get("/overview")
async def get_overview(
    request: Request, _: AdminOnly, window_minutes: WindowMinutes = 1440, team_id: uuid.UUID | None = None
) -> Overview:
    postgres_pool = request.app.state.connections.postgres_pool
    bucket_s = max(60, window_minutes * 60 // CHART_POINTS)
    totals = await postgres_pool.fetchrow(OVERVIEW, window_minutes, team_id)
    series_rows = await postgres_pool.fetch(TIME_SERIES, window_minutes, bucket_s, team_id)
    return Overview(
        window_minutes=window_minutes,
        requests=totals["requests"],
        errors=totals["errors"],
        rejected=totals["rejected"],
        cancelled=totals["cancelled"],
        error_rate=share(totals["errors"], totals["requests"]),
        p50_ms=totals["p50_ms"],
        p95_ms=totals["p95_ms"],
        overhead_p50_ms=totals["overhead_p50_ms"],
        overhead_p95_ms=totals["overhead_p95_ms"],
        spend_inr=rupees(totals["cost_micro_inr"]),
        tokens=totals["tokens"],
        fallback_rate=share(totals["fallbacks"], totals["requests"]),
        cache_hit_rate=share(totals["cache_hits"], totals["cacheable"]),
        active_teams=totals["active_teams"],
        series=[
            {
                "at": series_row["bucket"],
                "requests": series_row["requests"],
                "errors": series_row["errors"],
                "rejected": series_row["rejected"],
                "p95_ms": series_row["p95_ms"],
                "spend_inr": rupees(series_row["cost_micro_inr"]),
            }
            for series_row in series_rows
        ],
    )


@router.get("/platform-spend")
async def get_platform_spend(request: Request, _: AdminOnly) -> PlatformSpend:
    # The same Redis counter the gateway checks, so the bar shows exactly what the cap sees.
    spent_micro_inr = await request.app.state.connections.redis_client.get(platform_spend_key(utc_day()))
    return PlatformSpend(
        daily_budget_inr=get_settings().platform_daily_budget_inr, spent_today_inr=rupees(int(spent_micro_inr or 0))
    )


@router.get("/teams")
async def list_teams(
    request: Request, _: AdminOnly, window_minutes: WindowMinutes = 1440, q: str | None = Query(None, max_length=100)
) -> list[TeamRow]:
    team_rows = await request.app.state.connections.postgres_pool.fetch(TEAMS, window_minutes, q or None)
    return [
        TeamRow(
            id=team_row["id"],
            name=team_row["name"],
            created_at=team_row["created_at"],
            budget_inr=None if team_row["budget_paise"] is None else team_row["budget_paise"] / 100,
            token_budget=team_row["token_budget"],
            blocked_topics=list(team_row["blocked_topics"]),
            requests=team_row["requests"],
            errors=team_row["errors"],
            rejected=team_row["rejected"],
            error_rate=share(team_row["errors"], team_row["requests"]),
            p95_ms=team_row["p95_ms"],
            window_spend_inr=rupees(team_row["window_cost_micro_inr"]),
            month_spend_inr=rupees(team_row["month_cost_micro_inr"]),
            month_tokens=team_row["month_tokens"],
            active_keys=team_row["active_keys"],
            route=None
            if team_row["strategy"] is None
            else {
                "strategy": team_row["strategy"],
                "candidates": list(team_row["candidates"]),
                "timeout_ms": team_row["timeout_ms"],
                "max_retries": team_row["max_retries"],
                "cache_enabled": team_row["cache_enabled"],
                "cache_threshold": round(team_row["cache_threshold"], 3),
                "cache_ttl_s": team_row["cache_ttl_s"],
            },
        )
        for team_row in team_rows
    ]


@router.get("/models")
async def list_models(request: Request, _: AdminOnly, window_minutes: WindowMinutes = 1440) -> list[ModelRow]:
    connections = request.app.state.connections
    catalog_models = [
        model
        for model in get_provider_catalog().models.values()
        if not get_provider_catalog().providers[model.provider].is_mock
    ]
    attempt_stats = {
        row["model_id"]: row for row in await connections.postgres_pool.fetch(MODEL_ATTEMPTS, window_minutes)
    }
    spend = {
        row["model_id"]: row["cost_micro_inr"]
        for row in await connections.postgres_pool.fetch(MODEL_SPEND, window_minutes)
    }
    pipeline = connections.redis_client.pipeline(transaction=False)
    for model in catalog_models:
        pipeline.hget(breaker_state_key(model.id), "state")
    breaker_states = await pipeline.execute()
    model_rows = []
    for model, breaker_state in zip(catalog_models, breaker_states, strict=True):
        stats = attempt_stats.get(model.id)
        attempts = stats["attempts"] if stats else 0
        model_rows.append(
            ModelRow(
                id=model.id,
                provider=model.provider,
                quality_score=model.quality_score,
                input_usd_per_million=model.input_usd_per_million,
                output_usd_per_million=model.output_usd_per_million,
                blended_usd_per_million=model.blended_usd_per_million,
                breaker=(breaker_state or b"closed").decode(),
                attempts=attempts,
                succeeded=stats["succeeded"] if stats else 0,
                failed=stats["failed"] if stats else 0,
                skipped=stats["skipped"] if stats else 0,
                success_rate=share(stats["succeeded"], attempts - stats["skipped"])
                if stats and attempts > stats["skipped"]
                else None,
                p50_ms=stats["p50_ms"] if stats else None,
                p95_ms=stats["p95_ms"] if stats else None,
                spend_inr=rupees(spend.get(model.id, 0)),
            )
        )
    return sorted(model_rows, key=lambda model_row: -model_row.attempts)


@router.get("/traces")
async def list_traces(
    request: Request,
    _: AdminOnly,
    team_id: uuid.UUID | None = None,
    session_id: str | None = Query(None, max_length=200),
    status: str | None = Query(None, pattern="^(ok|error|cancelled)$"),
    model_id: str | None = Query(None, max_length=200),
    cursor: str | None = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
) -> TracePage:
    before_at, before_id = parse_cursor(cursor)
    trace_rows = await request.app.state.connections.postgres_pool.fetch(
        TRACE_LIST, team_id, session_id, status, model_id, before_at, before_id, limit
    )
    next_cursor = (
        f"{trace_rows[-1]['started_at'].isoformat()}|{trace_rows[-1]['id']}" if len(trace_rows) == limit else None
    )
    return TracePage(traces=[trace_view(trace_row) for trace_row in trace_rows], next_cursor=next_cursor)


@router.get("/traces/{request_id}")
async def get_trace(request: Request, _: AdminOnly, request_id: str) -> dict[str, Any]:
    trace_row = await request.app.state.connections.postgres_pool.fetchrow(TRACE_DETAIL, request_id[:200])
    if trace_row is None:
        raise HTTPException(404, "No such trace")
    return trace_view(trace_row)


def parse_cursor(cursor: str | None) -> tuple[datetime.datetime | None, int | None]:
    if not cursor:
        return None, None
    try:
        started_at, row_id = cursor.split("|")
        return datetime.datetime.fromisoformat(started_at), int(row_id)
    except ValueError as error:
        raise HTTPException(400, "Bad cursor") from error
