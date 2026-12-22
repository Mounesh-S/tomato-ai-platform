import asyncio
import contextlib
import logging

import redis.asyncio as aioredis

from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceRecord

logger = logging.getLogger("trace_publisher")

MAX_QUEUED_TRACES = 10_000
MAX_BATCH_TRACES = 500
FLUSH_INTERVAL_S = 0.5
# Caps Redis memory if the trace worker is down for long: the oldest unread traces are dropped first.
MAX_STREAM_LENGTH = 50_000


class TracePublisher:
    # Requests only drop their trace in a memory queue; a background task sends them to Redis in batches.
    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._redis_client = redis_client
        self._queued_traces: asyncio.Queue[TraceRecord] = asyncio.Queue(maxsize=MAX_QUEUED_TRACES)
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

    def publish(self, trace_record: TraceRecord) -> None:
        try:
            self._queued_traces.put_nowait(trace_record)
        except asyncio.QueueFull:
            logger.error("trace queue full, dropped trace for request %s", trace_record.request_id)

    async def _flush_forever(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            while await self._flush_batch() == MAX_BATCH_TRACES:
                pass

    async def _flush_batch(self) -> int:
        batch: list[TraceRecord] = []
        while not self._queued_traces.empty() and len(batch) < MAX_BATCH_TRACES:
            batch.append(self._queued_traces.get_nowait())
        if not batch:
            return 0
        pipeline = self._redis_client.pipeline(transaction=False)
        for trace_record in batch:
            try:
                encoded_record = trace_record.to_json()
            except TypeError:
                # One unencodable trace must not stop the sender for every later request.
                logger.exception("dropping trace %s that cannot be encoded", trace_record.request_id)
                continue
            pipeline.xadd(TRACE_STREAM, {TRACE_FIELD: encoded_record}, maxlen=MAX_STREAM_LENGTH, approximate=True)
        try:
            await pipeline.execute()
        except (OSError, aioredis.RedisError) as error:
            logger.error("could not send %d traces to redis: %r", len(batch), error)
        return len(batch)
