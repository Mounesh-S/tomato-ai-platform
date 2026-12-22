import datetime
import uuid
from typing import Annotated, Any, Literal, Self

import orjson
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from control_plane.prompts import PROMPT_NAME_PATTERN
from control_plane.team_auth import TeamFromKey
from tomato_common.provider_catalog import get_provider_catalog

router = APIRouter(prefix="/api/evals")

MAX_ITEMS = 200
MAX_CALLS_PER_RUN = 2_000

INSERT_DATASET = """
INSERT INTO eval_datasets (team_id, name, scorer, judge_model) VALUES ($1, $2, $3, $4)
ON CONFLICT (team_id, name) DO NOTHING RETURNING id
"""
INSERT_ITEM = "INSERT INTO eval_items (dataset_id, position, variables, expected) VALUES ($1, $2, $3::jsonb, $4::jsonb)"
LIST_DATASETS = """
SELECT d.name, d.scorer, d.judge_model, (SELECT count(*) FROM eval_items i WHERE i.dataset_id = d.id) AS items
FROM eval_datasets d WHERE d.team_id = $1 ORDER BY d.name
"""
FIND_DATASET = """
SELECT d.id, d.scorer, d.judge_model, (SELECT count(*) FROM eval_items i WHERE i.dataset_id = d.id) AS items
FROM eval_datasets d WHERE d.team_id = $1 AND d.name = $2
"""
EXISTING_VERSIONS = """
SELECT coalesce(array_agg(v.version), '{}') FROM prompt_versions v JOIN prompts p ON p.id = v.prompt_id
WHERE p.team_id = $1 AND p.name = $2 AND v.version = ANY($3)
"""
INSERT_RUN = """
INSERT INTO eval_runs (team_id, dataset_id, prompt_name, prompt_versions, models)
VALUES ($1, $2, $3, $4, $5) RETURNING id
"""
FIND_RUN = """
SELECT r.id, d.name AS dataset, d.scorer, r.prompt_name, r.prompt_versions, r.models, r.status, r.error,
       r.created_at, r.started_at, r.finished_at
FROM eval_runs r JOIN eval_datasets d ON d.id = r.dataset_id WHERE r.team_id = $1 AND r.id = $2
"""
LIST_RUNS = """
SELECT r.id, d.name AS dataset, r.prompt_name, r.prompt_versions, r.models, r.status, r.created_at
FROM eval_runs r JOIN eval_datasets d ON d.id = r.dataset_id WHERE r.team_id = $1
ORDER BY r.created_at DESC LIMIT 50
"""
# Failures count as a score of 0, so a version that errors a lot can't look accurate.
RUN_REPORT = """
SELECT prompt_version, model_id, count(*) AS items,
       avg(coalesce(score, 0)) AS accuracy,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE error IS NULL) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE error IS NULL) AS p95_ms,
       sum(cost_micro_inr) AS cost_micro_inr,
       sum(judge_cost_micro_inr) AS judge_cost_micro_inr,
       count(*) FILTER (WHERE error IS NOT NULL) AS failures
FROM eval_results WHERE run_id = $1
GROUP BY prompt_version, model_id ORDER BY prompt_version, model_id
"""

ScorerName = Literal["exact", "json_fields", "llm_judge"]


class EvalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variables: dict[str, Any] = Field(default_factory=dict)
    expected: Any


class NewDataset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=PROMPT_NAME_PATTERN)
    scorer: ScorerName
    judge_model: str | None = None
    items: list[EvalItem] = Field(min_length=1, max_length=MAX_ITEMS)

    @model_validator(mode="after")
    def scorer_fits_items(self) -> Self:
        if self.scorer == "llm_judge":
            if self.judge_model not in get_provider_catalog().models:
                raise ValueError("llm_judge needs judge_model set to a known model")
        elif self.judge_model is not None:
            raise ValueError("judge_model is only used by the llm_judge scorer")
        if self.scorer == "json_fields" and not all(isinstance(item.expected, dict) for item in self.items):
            raise ValueError("json_fields needs every item's expected to be a JSON object")
        if self.scorer == "exact" and not all(isinstance(item.expected, str) for item in self.items):
            raise ValueError("exact needs every item's expected to be a string")
        return self


class NewRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset: str
    prompt: str = Field(pattern=PROMPT_NAME_PATTERN)
    versions: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=4)
    models: list[str] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def models_are_known(self) -> Self:
        unknown_models = set(self.models) - get_provider_catalog().models.keys()
        if unknown_models:
            raise ValueError(f"unknown models: {sorted(unknown_models)}")
        return self


class DatasetSummary(BaseModel):
    name: str
    scorer: str
    judge_model: str | None
    items: int


class RunSummary(BaseModel):
    run_id: uuid.UUID
    dataset: str
    prompt: str
    versions: list[int]
    models: list[str]
    status: str
    created_at: datetime.datetime


class ReportRow(BaseModel):
    prompt_version: int
    model: str
    items: int
    accuracy: float
    p50_ms: float | None
    p95_ms: float | None
    cost_inr: float
    judge_cost_inr: float
    failures: int


class RunReport(RunSummary):
    scorer: str
    error: str | None
    started_at: datetime.datetime | None
    finished_at: datetime.datetime | None
    results: list[ReportRow]
    best: ReportRow | None


@router.post("/datasets", status_code=201)
async def create_dataset(request: Request, team: TeamFromKey, new_dataset: NewDataset) -> DatasetSummary:
    async with request.app.state.connections.postgres_pool.acquire() as connection, connection.transaction():
        dataset_id = await connection.fetchval(
            INSERT_DATASET, team.team_id, new_dataset.name, new_dataset.scorer, new_dataset.judge_model
        )
        if dataset_id is None:
            # Results must stay comparable, so a test set is never changed: save a new name instead.
            raise HTTPException(409, f"Dataset '{new_dataset.name}' already exists")
        await connection.executemany(
            INSERT_ITEM,
            [
                (dataset_id, position, orjson.dumps(item.variables).decode(), orjson.dumps(item.expected).decode())
                for position, item in enumerate(new_dataset.items)
            ],
        )
    return DatasetSummary(
        name=new_dataset.name,
        scorer=new_dataset.scorer,
        judge_model=new_dataset.judge_model,
        items=len(new_dataset.items),
    )


@router.get("/datasets")
async def list_datasets(request: Request, team: TeamFromKey) -> list[DatasetSummary]:
    dataset_rows = await request.app.state.connections.postgres_pool.fetch(LIST_DATASETS, team.team_id)
    return [DatasetSummary(**dict(dataset_row)) for dataset_row in dataset_rows]


@router.post("/runs", status_code=202)
async def start_run(request: Request, team: TeamFromKey, new_run: NewRun) -> RunSummary:
    postgres_pool = request.app.state.connections.postgres_pool
    dataset_row = await postgres_pool.fetchrow(FIND_DATASET, team.team_id, new_run.dataset)
    if dataset_row is None:
        raise HTTPException(404, f"No dataset named '{new_run.dataset}'")
    if dataset_row["judge_model"] in new_run.models:
        raise HTTPException(422, "The judge model must not be one of the models being tested")
    versions, models = sorted(set(new_run.versions)), sorted(set(new_run.models))
    missing_versions = set(versions) - set(
        await postgres_pool.fetchval(EXISTING_VERSIONS, team.team_id, new_run.prompt, versions)
    )
    if missing_versions:
        raise HTTPException(404, f"Prompt '{new_run.prompt}' has no versions {sorted(missing_versions)}")
    if dataset_row["items"] * len(versions) * len(models) > MAX_CALLS_PER_RUN:
        raise HTTPException(422, f"A run may make at most {MAX_CALLS_PER_RUN} model calls")
    run_id = await postgres_pool.fetchval(INSERT_RUN, team.team_id, dataset_row["id"], new_run.prompt, versions, models)
    return RunSummary(
        run_id=run_id,
        dataset=new_run.dataset,
        prompt=new_run.prompt,
        versions=versions,
        models=models,
        status="queued",
        created_at=datetime.datetime.now(datetime.UTC),
    )


@router.get("/runs")
async def list_runs(request: Request, team: TeamFromKey) -> list[RunSummary]:
    run_rows = await request.app.state.connections.postgres_pool.fetch(LIST_RUNS, team.team_id)
    return [
        RunSummary(
            run_id=run_row["id"],
            dataset=run_row["dataset"],
            prompt=run_row["prompt_name"],
            versions=run_row["prompt_versions"],
            models=run_row["models"],
            status=run_row["status"],
            created_at=run_row["created_at"],
        )
        for run_row in run_rows
    ]


@router.get("/runs/{run_id}")
async def get_run_report(request: Request, team: TeamFromKey, run_id: uuid.UUID) -> RunReport:
    postgres_pool = request.app.state.connections.postgres_pool
    run_row = await postgres_pool.fetchrow(FIND_RUN, team.team_id, run_id)
    if run_row is None:
        raise HTTPException(404, "No such run")
    results = [
        ReportRow(
            prompt_version=report_row["prompt_version"],
            model=report_row["model_id"],
            items=report_row["items"],
            accuracy=round(report_row["accuracy"], 4),
            p50_ms=round(report_row["p50_ms"], 1) if report_row["p50_ms"] is not None else None,
            p95_ms=round(report_row["p95_ms"], 1) if report_row["p95_ms"] is not None else None,
            cost_inr=report_row["cost_micro_inr"] / 1_000_000,
            judge_cost_inr=report_row["judge_cost_micro_inr"] / 1_000_000,
            failures=report_row["failures"],
        )
        for report_row in await postgres_pool.fetch(RUN_REPORT, run_id)
    ]
    # Best = most accurate, then cheapest: the version a promote would pick.
    best = max(results, key=lambda row: (row.accuracy, -row.cost_inr), default=None)
    return RunReport(
        run_id=run_row["id"],
        dataset=run_row["dataset"],
        prompt=run_row["prompt_name"],
        versions=run_row["prompt_versions"],
        models=run_row["models"],
        status=run_row["status"],
        created_at=run_row["created_at"],
        scorer=run_row["scorer"],
        error=run_row["error"],
        started_at=run_row["started_at"],
        finished_at=run_row["finished_at"],
        results=results,
        best=best,
    )
