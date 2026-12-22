import asyncio
import contextlib
import logging
from typing import cast

import asyncpg
import redis.asyncio as aioredis

from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceRecord
from trace_worker.trace_writer import TraceWriter

logger = logging.getLogger("trace_consumer")

CONSUMER_GROUP = "trace-writers"
MAX_BATCH_TRACES = 500
# Must stay under the Redis client's socket timeout, or the blocking read itself times out.
READ_BLOCK_MS = 1_000
# Traces read but never stored (a crash, or Postgres was down) are taken over after this long.
RECLAIM_IDLE_MS = 30_000
FAILURE_PAUSE_S = 1.0

StreamEntry = tuple[bytes, dict[bytes, bytes]]


class TraceConsumer:
    # Reads traces from the Redis stream as a consumer group and stores them in batches.
    # A trace is acknowledged only after it is stored, so a crash never loses it.
    def __init__(self, redis_client: aioredis.Redis, trace_writer: TraceWriter, consumer_name: str) -> None:
        self._redis_client = redis_client
        self._trace_writer = trace_writer
        self._consumer_name = consumer_name
        self._consume_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self.create_group()
        self._consume_task = asyncio.create_task(self._consume_forever())

    async def stop(self) -> None:
        if self._consume_task is not None:
            self._consume_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._consume_task

    async def create_group(self) -> None:
        try:
            await self._redis_client.xgroup_create(TRACE_STREAM, CONSUMER_GROUP, id="0", mkstream=True)
        except aioredis.ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise

    async def consume_once(self) -> int:
        entries = await self._reclaim_stale_entries() or await self._read_new_entries()
        if not entries:
            return 0
        trace_records = self._decode(entries)
        if trace_records:
            await self._trace_writer.write(trace_records)
        await self._redis_client.xack(TRACE_STREAM, CONSUMER_GROUP, *(entry_id for entry_id, _ in entries))
        return len(entries)

    async def _consume_forever(self) -> None:
        while True:
            try:
                await self.consume_once()
            except (OSError, TimeoutError, aioredis.RedisError, asyncpg.PostgresError) as error:
                # Unacknowledged traces stay pending in Redis and are reclaimed later.
                logger.error("could not store traces: %r", error)
                await asyncio.sleep(FAILURE_PAUSE_S)

    async def _reclaim_stale_entries(self) -> list[StreamEntry]:
        reclaimed = await self._redis_client.xautoclaim(
            TRACE_STREAM, CONSUMER_GROUP, self._consumer_name, RECLAIM_IDLE_MS, "0-0", count=MAX_BATCH_TRACES
        )
        stale_entries: list[StreamEntry] = reclaimed[1]
        return stale_entries

    async def _read_new_entries(self) -> list[StreamEntry]:
        streams = await self._redis_client.xreadgroup(
            CONSUMER_GROUP, self._consumer_name, {TRACE_STREAM: ">"}, count=MAX_BATCH_TRACES, block=READ_BLOCK_MS
        )
        # The client speaks RESP2, so the reply is [[stream_name, entries]], or empty after the block time.
        stream_replies = cast("list[tuple[bytes, list[StreamEntry]]]", streams)
        return stream_replies[0][1] if stream_replies else []

    @staticmethod
    def _decode(entries: list[StreamEntry]) -> list[TraceRecord]:
        trace_records = []
        for entry_id, fields in entries:
            try:
                trace_records.append(TraceRecord.from_json(fields[TRACE_FIELD]))
            except (KeyError, TypeError, ValueError):
                # A broken entry would block the stream forever, so it is skipped and acknowledged.
                logger.exception("skipping unreadable trace entry %s", entry_id)
        return trace_records
