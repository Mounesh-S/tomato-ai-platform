from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import Literal

from fastapi import FastAPI, Response
from pydantic import BaseModel

from tomato_common.connections import Connections
from tomato_common.health import HealthMonitor
from tomato_common.settings import get_settings

# Runs after connections open and is closed before they close.
ServiceSetup = Callable[[FastAPI, Connections], AbstractAsyncContextManager[None]]


class HealthReport(BaseModel):
    service: str
    status: Literal["ok", "degraded"]
    checks: dict[str, bool]


def create_service(
    name: str,
    *,
    health_path: str,
    postgres_pool_size: int = 10,
    setup: ServiceSetup | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def open_and_close_connections(app: FastAPI) -> AsyncIterator[None]:
        connections = await Connections.open(get_settings(), postgres_pool_size)
        app.state.connections = connections
        app.state.health_monitor = HealthMonitor(connections.health_checks())
        try:
            async with setup(app, connections) if setup else nullcontext():
                yield
        finally:
            await connections.close()

    app = FastAPI(title=f"Tomato {name}", lifespan=open_and_close_connections)

    # Docker's own probe: proves the process is up without touching Postgres or Redis.
    @app.get("/livez", include_in_schema=False)
    async def report_alive() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(health_path, include_in_schema=False)
    async def report_health(response: Response) -> HealthReport:
        check_results = await app.state.health_monitor.check_all()
        all_healthy = all(check_results.values())
        response.status_code = 200 if all_healthy else 503
        return HealthReport(service=name, status="ok" if all_healthy else "degraded", checks=check_results)

    return app
