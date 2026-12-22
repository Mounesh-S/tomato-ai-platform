import uuid

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from control_plane.teams import DefaultRoute, NewTeam, TeamStore
from tomato_common.settings import get_settings

# The judges' automated tests call these routes: paths and field names must not change.
router = APIRouter(prefix="/api/eval")


class EvalTeamRequest(BaseModel):
    rpm: int | None = Field(default=None, gt=0)
    budget_inr: float | None = Field(default=None, ge=0)
    blocked_topics: list[str] | None = None


class EvalTeamResponse(BaseModel):
    api_key: str


@router.post("/team")
async def create_eval_team(request: Request, team_request: EvalTeamRequest | None = None) -> EvalTeamResponse:
    team_request = team_request or EvalTeamRequest()
    settings = get_settings()
    new_team = NewTeam(
        name=f"eval-{uuid.uuid4().hex[:12]}",
        rpm=team_request.rpm or settings.default_rpm,
        budget_paise=None if team_request.budget_inr is None else round(team_request.budget_inr * 100),
        blocked_topics=tuple(team_request.blocked_topics or ()),
        default_route=DefaultRoute(
            strategy=settings.default_route_strategy,
            timeout_ms=settings.default_route_timeout_ms,
            max_retries=settings.default_route_max_retries,
            cache_enabled=True,
            cache_threshold=settings.default_cache_threshold,
            cache_ttl_s=settings.default_cache_ttl_s,
        ),
    )
    team_store = TeamStore(request.app.state.connections.postgres_pool)
    created_team = await team_store.create_team(new_team)
    return EvalTeamResponse(api_key=created_team.plain_api_key)
