import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from tomato_common.connections import Connections
from tomato_common.service import create_service
from trace_worker.trace_consumer import TraceConsumer
from trace_worker.trace_writer import PostgresTraceWriter


@asynccontextmanager
async def set_up_trace_worker(app: FastAPI, connections: Connections) -> AsyncIterator[None]:
    trace_consumer = TraceConsumer(
        connections.redis_client, PostgresTraceWriter(connections.postgres_pool), consumer_name=socket.gethostname()
    )
    try:
        await trace_consumer.start()
        yield
    finally:
        await trace_consumer.stop()


app = create_service("trace-worker", health_path="/healthz", postgres_pool_size=4, setup=set_up_trace_worker)
