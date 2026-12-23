import logging
from typing import Protocol

import asyncpg
import orjson

from tomato_common.traces import TraceRecord

logger = logging.getLogger("trace_writer")

# A trace read twice (after a worker crash) is stored once.
INSERT_TRACE = """
INSERT INTO traces (request_id, started_at, team_id, api_key_id, session_id, route_name, strategy,
                    requested_model, provider, model_id, stream, status, http_status, error_type,
                    error_message, attempts, used_fallback, prompt_tokens, completion_tokens,
                    usage_estimated, cost_micro_inr, latency_ms, first_token_ms, gateway_overhead_ms,
                    pii_redacted_count, json_repair_used, cache_result, prompt_name, prompt_version,
                    experiment_arm)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24,
        $25, $26, $27, $28, $29, $30)
ON CONFLICT (request_id) DO NOTHING
"""


class TraceWriter(Protocol):
    async def write(self, trace_records: list[TraceRecord]) -> None: ...


class PostgresTraceWriter:
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def write(self, trace_records: list[TraceRecord]) -> None:
        try:
            await self._insert(trace_records)
        except (asyncpg.IntegrityConstraintViolationError, asyncpg.DataError):
            # One bad row (say, its team was just deleted) must not keep the whole batch out forever.
            for trace_record in trace_records:
                try:
                    await self._insert([trace_record])
                except (asyncpg.IntegrityConstraintViolationError, asyncpg.DataError):
                    logger.exception("dropping trace %s that postgres refuses", trace_record.request_id)

    async def _insert(self, trace_records: list[TraceRecord]) -> None:
        await self._postgres_pool.executemany(
            INSERT_TRACE,
            [
                (
                    record.request_id,
                    record.started_at,
                    record.team_id,
                    record.api_key_id,
                    record.session_id,
                    record.route_name,
                    record.strategy,
                    record.requested_model,
                    record.provider,
                    record.model_id,
                    record.stream,
                    record.status.value,
                    record.http_status,
                    record.error_type,
                    record.error_message,
                    orjson.dumps(record.attempts).decode(),
                    record.used_fallback,
                    record.prompt_tokens,
                    record.completion_tokens,
                    record.usage_estimated,
                    record.cost_micro_inr,
                    record.latency_ms,
                    record.first_token_ms,
                    record.gateway_overhead_ms,
                    record.pii_redacted_count,
                    record.json_repair_used,
                    record.cache_result,
                    record.prompt_name,
                    record.prompt_version,
                    record.experiment_arm,
                )
                for record in trace_records
            ],
        )
