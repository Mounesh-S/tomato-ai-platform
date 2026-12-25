import contextlib
import hmac
import re
from collections.abc import AsyncIterator, Awaitable
from typing import Annotated, Any

import asyncpg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from tomato_common.settings import get_settings
from tomato_mcp.platform_report import PlatformReport, UnknownTeamError

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
# Every connection gives up the app login's rights and keeps only the reader role's, in read-only mode.
READER_SESSION = {"role": "tomato_reader", "default_transaction_read_only": "on", "application_name": "tomato-mcp"}
POSTGRES_QUERY_TIMEOUT_S = 10.0

Hours = Annotated[int, Field(ge=1, le=2160, description="How many hours back to look; 24 = the last day.")]
Limit = Annotated[int, Field(ge=1, le=50, description="Most rows to return.")]
TeamName = Annotated[str, Field(min_length=1, max_length=100, description="Team name, as list_teams shows it.")]

mcp = MCPServer(
    name="tomato-platform",
    instructions=(
        "Read-only reports on the Tomato AI gateway: teams, spend in rupees, traffic, errors, model health, cache, "
        "and A/B and shadow tests. Money is in INR. Start with list_teams when a team name is unclear."
    ),
)


class ReportHolder:
    # The pool opens with the app, after the tools are defined.
    report: PlatformReport | None = None

    @classmethod
    def get(cls) -> PlatformReport:
        if cls.report is None:
            raise ToolError("The server is still starting")
        return cls.report


async def answer[Result](question: Awaitable[Result]) -> Result:
    # A wrong team name is the caller's mistake: it goes back as a tool error the model can read and fix.
    try:
        return await question
    except UnknownTeamError as error:
        raise ToolError(str(error)) from error


@mcp.tool(annotations=READ_ONLY)
async def list_teams() -> list[dict[str, Any]]:
    """Every team with its spend this month and its monthly budget."""
    return await answer(ReportHolder.get().list_teams())


@mcp.tool(annotations=READ_ONLY)
async def top_spending_teams(hours: Hours = 24, limit: Limit = 5) -> list[dict[str, Any]]:
    """Teams that spent the most in the last N hours, with requests and tokens."""
    return await answer(ReportHolder.get().top_spending_teams(hours, limit))


@mcp.tool(annotations=READ_ONLY)
async def team_overview(team: TeamName, hours: Hours = 24) -> dict[str, Any]:
    """One team's traffic: requests, error and rejection rates, p50/p95 latency, spend, fallbacks, cache, models."""
    return await answer(ReportHolder.get().team_overview(team, hours))


@mcp.tool(annotations=READ_ONLY)
async def model_health(hours: Hours = 1) -> list[dict[str, Any]]:
    """Each model's attempts, success rate, breaker skips and latency, counting every fallback attempt."""
    return await answer(ReportHolder.get().model_health(hours))


@mcp.tool(annotations=READ_ONLY)
async def recent_errors(team: TeamName | None = None, limit: Limit = 10) -> list[dict[str, Any]]:
    """The latest failed or rejected requests, for one team or all of them."""
    return await answer(ReportHolder.get().recent_errors(team, limit))


@mcp.tool(annotations=READ_ONLY)
async def cache_stats(hours: Hours = 24, limit: Limit = 10) -> list[dict[str, Any]]:
    """Semantic cache hit rates per team: exact repeats and same-meaning questions."""
    return await answer(ReportHolder.get().cache_stats(hours, limit))


@mcp.tool(annotations=READ_ONLY)
async def experiments(team: TeamName) -> dict[str, Any]:
    """A team's running A/B test (side by side) and shadow test (agreement, success, cost)."""
    return await answer(ReportHolder.get().experiments(team))


class BearerTokenGate:
    # One shared secret; compared in constant time. With no token set, the server answers nothing.
    def __init__(self, app: ASGIApp, token: str) -> None:
        self._app = app
        self._token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            if not self._token:
                await PlainTextResponse("Not found", 404)(scope, receive, send)
                return
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, b"Bearer " + self._token):
                response = JSONResponse({"error": "invalid_token"}, 401, {"WWW-Authenticate": "Bearer"})
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)


@contextlib.asynccontextmanager
async def lifespan(_: Starlette) -> AsyncIterator[None]:
    settings = get_settings()
    postgres_pool = await asyncpg.create_pool(
        **settings.postgres_connect_args(),
        min_size=1,
        max_size=4,
        command_timeout=POSTGRES_QUERY_TIMEOUT_S,
        server_settings=READER_SESSION,
    )
    ReportHolder.report = PlatformReport(postgres_pool)
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        await postgres_pool.close()


async def livez(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def site_hosts(site_address: str) -> list[str]:
    # SITE_ADDRESS uses Caddy's syntax, so it may list several names: "a.example, b.example".
    return [host for host in re.split(r"[,\s]+", site_address) if host]


def build_app() -> Starlette:
    settings = get_settings()
    local_hosts = [f"localhost:{settings.http_port}", f"127.0.0.1:{settings.http_port}", "mcp-server:8000"]
    allowed_hosts = [*local_hosts, *site_hosts(settings.site_address)]
    mcp_app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # No browser origin is allowed: these tools are for AI clients, not web pages.
        transport_security=TransportSecuritySettings(allowed_hosts=allowed_hosts),
    )
    return Starlette(
        routes=[Route("/livez", livez), Mount("/", BearerTokenGate(mcp_app, settings.mcp_token.get_secret_value()))],
        lifespan=lifespan,
    )


app = build_app()
