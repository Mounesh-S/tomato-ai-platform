from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.responses import PlainTextResponse
from starlette.types import Receive, Scope, Send
from tomato_mcp.main import BearerTokenGate, site_hosts
from tomato_mcp.platform_report import PlatformReport, UnknownTeamError, bounded, share


async def inner_app(scope: Scope, receive: Receive, send: Send) -> None:
    await PlainTextResponse("tools")(scope, receive, send)


async def status_for(token: str, authorization: str | None) -> int:
    headers = {"Authorization": authorization} if authorization else {}
    transport = httpx.ASGITransport(app=BearerTokenGate(inner_app, token))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return (await client.post("/mcp", headers=headers)).status_code


@pytest.mark.parametrize(
    ("authorization", "status"),
    [("Bearer right-token", 200), ("Bearer wrong-token", 401), ("right-token", 401), (None, 401)],
)
async def test_only_the_exact_bearer_token_gets_through(authorization: str | None, status: int) -> None:
    assert await status_for("right-token", authorization) == status


async def test_without_a_configured_token_the_server_answers_nothing() -> None:
    assert await status_for("", "Bearer ") == 404


def test_numbers_from_callers_are_kept_in_range() -> None:
    assert [bounded(value, 1, 50) for value in (-5, 0, 7, 500)] == [1, 1, 7, 50]
    assert share(1, 4) == 0.25
    assert share(3, 0) is None


async def test_an_unknown_team_name_is_reported_not_guessed() -> None:
    postgres_pool = AsyncMock()
    postgres_pool.fetchrow.return_value = None
    with pytest.raises(UnknownTeamError, match="list_teams"):
        await PlatformReport(postgres_pool).team_overview("nobody", 24)
    postgres_pool.fetch.assert_not_called()


@pytest.mark.parametrize(
    ("site_address", "hosts"),
    [
        ("", []),
        ("a.example", ["a.example"]),
        ("a.example, b.example", ["a.example", "b.example"]),
        ("a.example b.example", ["a.example", "b.example"]),
    ],
)
def test_every_public_name_in_the_site_address_is_allowed(site_address: str, hosts: list[str]) -> None:
    assert site_hosts(site_address) == hosts
