import asyncio
import contextlib
import datetime
import logging
import uuid
from dataclasses import dataclass

import asyncpg

logger = logging.getLogger("usage_ledger")

MAX_QUEUED_ROWS = 10_000
MAX_BATCH_ROWS = 500
FLUSH_INTERVAL_S = 1.0

INSERT_LEDGER_ROW = """
INSERT INTO usage_ledger (team_id, api_key_id, request_id, provider, model_id,
                          prompt_tokens, completion_tokens, cost_micro_inr, usage_estimated)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
"""
TEAM_SPEND_SINCE = """
SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS spent_tokens,
       COALESCE(SUM(cost_micro_inr), 0) AS spent_micro_inr
FROM usage_ledger WHERE team_id = $1 AND created_at >= $2
"""


@dataclass(frozen=True, slots=True)
class LedgerRow:
    team_id: uuid.UUID
    api_key_id: uuid.UUID
    request_id: str
    provider: str
    model_id: str
    prompt_tokens: int
    completion_tokens: int
    cost_micro_inr: int
    usage_estimated: bool


@dataclass(frozen=True, slots=True)
class MonthSpend:
    spent_tokens: int
    spent_micro_inr: int


class UsageLedger:
    # Writes spend rows to Postgres in batches in the background, so requests never wait on it.
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool
        self._queued_rows: asyncio.Queue[LedgerRow] = asyncio.Queue(maxsize=MAX_QUEUED_ROWS)
        self._flush_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._flush_task = asyncio.create_task(self._flush_forever())

    async def stop(self) -> None:
        if self._flush_task is not None:
            self._flush_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flush_task
        while await self._flush_batch():
            pass

    def record(self, ledger_row: LedgerRow) -> None:
        try:
            self._queued_rows.put_nowait(ledger_row)
        except asyncio.QueueFull:
            logger.error("usage ledger queue full, dropped row for request %s", ledger_row.request_id)

    async def team_spend_since(self, team_id: uuid.UUID, month_start: datetime.datetime) -> MonthSpend:
        spend_row = await self._postgres_pool.fetchrow(TEAM_SPEND_SINCE, team_id, month_start)
        assert spend_row is not None  # noqa: S101 - an aggregate query always returns one row
        return MonthSpend(int(spend_row["spent_tokens"]), int(spend_row["spent_micro_inr"]))

    async def _flush_forever(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            while await self._flush_batch() == MAX_BATCH_ROWS:
                pass

    async def _flush_batch(self) -> int:
        batch: list[LedgerRow] = []
        while not self._queued_rows.empty() and len(batch) < MAX_BATCH_ROWS:
            batch.append(self._queued_rows.get_nowait())
        if not batch:
            return 0
        try:
            await self._postgres_pool.executemany(
                INSERT_LEDGER_ROW,
                [
                    (
                        row.team_id,
                        row.api_key_id,
                        row.request_id,
                        row.provider,
                        row.model_id,
                        row.prompt_tokens,
                        row.completion_tokens,
                        row.cost_micro_inr,
                        row.usage_estimated,
                    )
                    for row in batch
                ],
            )
        except (OSError, TimeoutError, asyncpg.PostgresError) as error:
            logger.error("could not write %d usage ledger rows: %r", len(batch), error)
        return len(batch)
