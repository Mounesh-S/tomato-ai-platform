from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from eval_runner.eval_runner import EvalRunner, RunnerSettings
from eval_runner.eval_store import EvalStore
from eval_runner.gateway_client import GatewayClient
from tomato_common.connections import Connections
from tomato_common.service import create_service
from tomato_common.settings import get_settings


@asynccontextmanager
async def set_up_eval_runner(app: FastAPI, connections: Connections) -> AsyncIterator[None]:
    settings = get_settings()
    gateway_client = GatewayClient(settings.gateway_internal_url, settings.eval_call_timeout_s)
    eval_runner = EvalRunner(
        EvalStore(connections.postgres_pool),
        gateway_client,
        RunnerSettings(
            concurrency=settings.eval_concurrency,
            poll_interval_s=settings.eval_poll_interval_s,
            run_key_rpm=settings.eval_runner_rpm,
        ),
    )
    try:
        await eval_runner.start()
        yield
    finally:
        await eval_runner.stop()
        await gateway_client.close()


app = create_service("eval-runner", health_path="/healthz", postgres_pool_size=4, setup=set_up_eval_runner)
