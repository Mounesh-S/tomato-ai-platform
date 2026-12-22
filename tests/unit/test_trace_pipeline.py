import fakeredis
import pytest

from gateway.tracing.request_trace import RequestTrace
from gateway.tracing.trace_publisher import TracePublisher
from tests.unit.helpers import make_team
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceRecord, TraceStatus
from trace_worker.trace_consumer import CONSUMER_GROUP, TraceConsumer


class FakeTraceWriter:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.stored: list[TraceRecord] = []

    async def write(self, trace_records: list[TraceRecord]) -> None:
        if self.fail:
            raise OSError("postgres is down")
        self.stored.extend(trace_records)


def make_record(request_id: str) -> TraceRecord:
    return RequestTrace(request_id, make_team(), session_id=None).finish(TraceStatus.OK, 200)


async def publish(redis_client: fakeredis.FakeAsyncRedis, *trace_records: TraceRecord) -> None:
    publisher = TracePublisher(redis_client)
    for trace_record in trace_records:
        publisher.publish(trace_record)
    await publisher.stop()  # flushes what is queued


async def make_consumer(redis_client: fakeredis.FakeAsyncRedis, trace_writer: FakeTraceWriter) -> TraceConsumer:
    consumer = TraceConsumer(redis_client, trace_writer, consumer_name="worker-1")
    await consumer.create_group()
    return consumer


async def pending_count(redis_client: fakeredis.FakeAsyncRedis) -> int:
    pending: dict[str, int] = await redis_client.xpending(TRACE_STREAM, CONSUMER_GROUP)
    return pending["pending"]


async def test_published_traces_are_stored_and_acknowledged() -> None:
    redis_client, trace_writer = fakeredis.FakeAsyncRedis(), FakeTraceWriter()
    consumer = await make_consumer(redis_client, trace_writer)
    await publish(redis_client, make_record("r1"), make_record("r2"))

    assert await consumer.consume_once() == 2
    assert [record.request_id for record in trace_writer.stored] == ["r1", "r2"]
    assert await pending_count(redis_client) == 0


async def test_traces_stay_pending_when_storing_fails() -> None:
    redis_client, trace_writer = fakeredis.FakeAsyncRedis(), FakeTraceWriter(fail=True)
    consumer = await make_consumer(redis_client, trace_writer)
    await publish(redis_client, make_record("r1"))

    with pytest.raises(OSError, match="postgres is down"):
        await consumer.consume_once()
    assert await pending_count(redis_client) == 1


async def test_unreadable_entry_is_skipped_not_stuck() -> None:
    redis_client, trace_writer = fakeredis.FakeAsyncRedis(), FakeTraceWriter()
    consumer = await make_consumer(redis_client, trace_writer)
    await redis_client.xadd(TRACE_STREAM, {TRACE_FIELD: b"not json"})
    await publish(redis_client, make_record("r1"))

    assert await consumer.consume_once() == 2
    assert [record.request_id for record in trace_writer.stored] == ["r1"]
    assert await pending_count(redis_client) == 0
