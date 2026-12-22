import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg
import orjson

from tomato_common.api_keys import generate_api_key

# Only one runner works at a time, so a run still marked running was cut off by a restart.
REQUEUE_INTERRUPTED = "UPDATE eval_runs SET status = 'queued' WHERE status = 'running'"
CLAIM_NEXT_RUN = """
UPDATE eval_runs r SET status = 'running', started_at = coalesce(r.started_at, now())
FROM eval_datasets d
WHERE r.id = (SELECT id FROM eval_runs WHERE status = 'queued' ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
  AND d.id = r.dataset_id
RETURNING r.id, r.team_id, r.dataset_id, r.prompt_name, r.prompt_versions, r.models, d.scorer, d.judge_model
"""
DATASET_ITEMS = "SELECT id, variables, expected FROM eval_items WHERE dataset_id = $1 ORDER BY position"
FINISHED_RESULTS = "SELECT item_id, prompt_version, model_id FROM eval_results WHERE run_id = $1"
SAVE_RESULT = """
INSERT INTO eval_results (run_id, item_id, prompt_version, model_id, output, score, latency_ms,
                          cost_micro_inr, judge_cost_micro_inr, error)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT DO NOTHING
"""
FINISH_RUN = "UPDATE eval_runs SET status = $2, error = $3, finished_at = now() WHERE id = $1"
INSERT_RUN_KEY = "INSERT INTO api_keys (team_id, key_hash, prefix, rpm) VALUES ($1, $2, $3, $4) RETURNING id"
REVOKE_KEY = "UPDATE api_keys SET revoked_at = now() WHERE id = $1"


@dataclass(frozen=True, slots=True)
class ClaimedRun:
    run_id: uuid.UUID
    team_id: uuid.UUID
    dataset_id: uuid.UUID
    prompt_name: str
    prompt_versions: list[int]
    models: list[str]
    scorer: str
    judge_model: str | None


@dataclass(frozen=True, slots=True)
class DatasetItem:
    item_id: uuid.UUID
    variables: dict[str, Any]
    expected: Any


@dataclass(frozen=True, slots=True)
class EvalResult:
    item_id: uuid.UUID
    prompt_version: int
    model_id: str
    output: str | None
    score: float | None
    latency_ms: float | None
    cost_micro_inr: int
    judge_cost_micro_inr: int
    error: str | None


@dataclass(frozen=True, slots=True)
class RunKey:
    key_id: uuid.UUID
    plain_key: str


class EvalStore:
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def requeue_interrupted_runs(self) -> None:
        await self._postgres_pool.execute(REQUEUE_INTERRUPTED)

    async def claim_next_run(self) -> ClaimedRun | None:
        run_row = await self._postgres_pool.fetchrow(CLAIM_NEXT_RUN)
        if run_row is None:
            return None
        return ClaimedRun(
            run_id=run_row["id"],
            team_id=run_row["team_id"],
            dataset_id=run_row["dataset_id"],
            prompt_name=run_row["prompt_name"],
            prompt_versions=list(run_row["prompt_versions"]),
            models=list(run_row["models"]),
            scorer=run_row["scorer"],
            judge_model=run_row["judge_model"],
        )

    async def dataset_items(self, dataset_id: uuid.UUID) -> list[DatasetItem]:
        item_rows = await self._postgres_pool.fetch(DATASET_ITEMS, dataset_id)
        return [
            DatasetItem(item_row["id"], orjson.loads(item_row["variables"]), orjson.loads(item_row["expected"]))
            for item_row in item_rows
        ]

    async def finished_results(self, run_id: uuid.UUID) -> set[tuple[uuid.UUID, int, str]]:
        result_rows = await self._postgres_pool.fetch(FINISHED_RESULTS, run_id)
        return {(row["item_id"], row["prompt_version"], row["model_id"]) for row in result_rows}

    async def save_result(self, run_id: uuid.UUID, eval_result: EvalResult) -> None:
        await self._postgres_pool.execute(
            SAVE_RESULT,
            run_id,
            eval_result.item_id,
            eval_result.prompt_version,
            eval_result.model_id,
            eval_result.output,
            eval_result.score,
            eval_result.latency_ms,
            eval_result.cost_micro_inr,
            eval_result.judge_cost_micro_inr,
            eval_result.error,
        )

    async def finish_run(self, run_id: uuid.UUID, status: str, error: str | None = None) -> None:
        await self._postgres_pool.execute(FINISH_RUN, run_id, status, error)

    async def create_run_key(self, team_id: uuid.UUID, rpm: int) -> RunKey:
        # A key that lives only for this run and only in memory: no plain key is ever stored.
        api_key = generate_api_key()
        key_id = await self._postgres_pool.fetchval(
            INSERT_RUN_KEY, team_id, api_key.key_hash, api_key.display_prefix, rpm
        )
        return RunKey(key_id=key_id, plain_key=api_key.plain_key)

    async def revoke_key(self, key_id: uuid.UUID) -> None:
        await self._postgres_pool.execute(REVOKE_KEY, key_id)
