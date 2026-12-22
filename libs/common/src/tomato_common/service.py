from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Response
from pydantic import BaseModel

from tomato_common.health import HealthMonitor
from tomato_common.resources import Resources
from tomato_common.settings import get_settings


class HealthReport(BaseModel):
    service: str
    status: Literal["ok", "degraded"]
    checks: dict[str, bool]


def create_service(name: str, *, health_path: str, db_pool_size: int = 10) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resources = await Resources.open(get_settings(), db_pool_size)
        app.state.resources = resources
        app.state.health = HealthMonitor(resources.health_checks())
        try:
            yield
        finally:
            await resources.close()

    app = FastAPI(title=f"Tomato {name}", lifespan=lifespan)

    # Docker's own probe: proves the process is up without touching Postgres or Redis.
    @app.get("/livez", include_in_schema=False)
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(health_path, include_in_schema=False)
    async def health(response: Response) -> HealthReport:
        checks = await app.state.health.status()
        healthy = all(checks.values())
        response.status_code = 200 if healthy else 503
        return HealthReport(service=name, status="ok" if healthy else "degraded", checks=checks)

    return app
