import dataclasses
import datetime
import uuid
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field, field_validator

from control_plane.admin_auth import AdminOnly
from control_plane.teams import DEFAULT_ROUTE_NAME, NewTeam, RouteSettings, TeamLimits, TeamStore
from tomato_common.provider_catalog import get_provider_catalog
from tomato_common.routing_names import ROUTING_STRATEGY_NAMES
from tomato_common.settings import get_settings

router = APIRouter(prefix="/api/admin/teams")
# Same rule as prompt labels: short, lowercase, safe in a header.
RouteName = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]


class TeamLimitsInput(BaseModel):
    # null means "no limit".
    budget_inr: float | None = Field(default=None, ge=0, le=10_000_000)
    token_budget: int | None = Field(default=None, ge=0)
    blocked_topics: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("blocked_topics")
    @classmethod
    def clean_topics(cls, topics: list[str]) -> list[str]:
        return sorted({topic.strip().lower()[:100] for topic in topics if topic.strip()})

    def as_limits(self) -> TeamLimits:
        budget_paise = None if self.budget_inr is None else round(self.budget_inr * 100)
        return TeamLimits(budget_paise, self.token_budget, tuple(self.blocked_topics))


class NewTeamInput(TeamLimitsInput):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
    rpm: int | None = Field(default=None, gt=0, le=100_000)


class RouteInput(BaseModel):
    strategy: str
    candidates: list[str] = Field(default_factory=list, max_length=20)
    timeout_ms: int = Field(ge=1_000, le=300_000)
    max_retries: int = Field(ge=0, le=5)
    cache_enabled: bool
    cache_threshold: float = Field(ge=0.5, le=1.0)
    cache_ttl_s: int = Field(gt=0, le=30 * 86_400)

    @field_validator("strategy")
    @classmethod
    def known_strategy(cls, strategy: str) -> str:
        if strategy not in ROUTING_STRATEGY_NAMES:
            raise ValueError(f"strategy must be one of {', '.join(ROUTING_STRATEGY_NAMES)}")
        return strategy

    @field_validator("candidates")
    @classmethod
    def known_models(cls, candidates: list[str]) -> list[str]:
        unknown = [model_id for model_id in candidates if model_id not in get_provider_catalog().models]
        if unknown:
            raise ValueError(f"unknown models: {', '.join(unknown)}")
        return list(dict.fromkeys(candidates))

    def as_route(self) -> RouteSettings:
        return RouteSettings(
            strategy=self.strategy,
            timeout_ms=self.timeout_ms,
            max_retries=self.max_retries,
            cache_enabled=self.cache_enabled,
            cache_threshold=self.cache_threshold,
            cache_ttl_s=self.cache_ttl_s,
            candidates=tuple(self.candidates),
        )


class NewKeyInput(BaseModel):
    rpm: int | None = Field(default=None, gt=0, le=100_000)


class CreatedTeamView(BaseModel):
    team_id: uuid.UUID
    api_key: str


class CreatedKeyView(BaseModel):
    key_id: uuid.UUID
    api_key: str


class KeyView(BaseModel):
    key_id: uuid.UUID
    prefix: str
    rpm: int | None
    created_at: datetime.datetime
    revoked_at: datetime.datetime | None


def team_store(request: Request) -> TeamStore:
    return TeamStore(request.app.state.connections.postgres_pool)


def not_found_unless(found: bool) -> None:
    if not found:
        raise HTTPException(404, "No such team or key")


@router.post("", status_code=201)
async def create_team(request: Request, _: AdminOnly, new_team: NewTeamInput) -> CreatedTeamView:
    settings = get_settings()
    limits = new_team.as_limits()
    try:
        created_team = await team_store(request).create_team(
            NewTeam(
                name=new_team.name.strip(),
                rpm=new_team.rpm or settings.default_rpm,
                default_route=RouteSettings.from_settings(settings),
                token_budget=limits.token_budget,
                budget_paise=limits.budget_paise,
                blocked_topics=limits.blocked_topics,
            )
        )
    except asyncpg.UniqueViolationError as error:
        raise HTTPException(409, "A team with that name exists") from error
    # The only time the plain key is shown.
    return CreatedTeamView(team_id=created_team.team_id, api_key=created_team.plain_api_key)


@router.put("/{team_id}/limits", status_code=204)
async def update_limits(request: Request, _: AdminOnly, team_id: uuid.UUID, limits: TeamLimitsInput) -> None:
    not_found_unless(await team_store(request).update_limits(team_id, limits.as_limits()))


@router.get("/{team_id}/routes")
async def list_routes(request: Request, _: AdminOnly, team_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    return {name: dataclasses.asdict(route) for name, route in (await team_store(request).list_routes(team_id)).items()}


@router.put("/{team_id}/routes/{route_name}", status_code=204)
async def save_route(
    request: Request, _: AdminOnly, team_id: uuid.UUID, route_name: RouteName, route: RouteInput
) -> None:
    not_found_unless(await team_store(request).save_route(team_id, route_name, route.as_route()))


@router.delete("/{team_id}/routes/{route_name}", status_code=204)
async def delete_route(request: Request, _: AdminOnly, team_id: uuid.UUID, route_name: RouteName) -> None:
    if route_name == DEFAULT_ROUTE_NAME:
        raise HTTPException(409, "The default route can be changed but not deleted")
    # An A/B test on this route ends with it (the database cascades).
    not_found_unless(await team_store(request).delete_route(team_id, route_name))


@router.get("/{team_id}/keys")
async def list_keys(request: Request, _: AdminOnly, team_id: uuid.UUID) -> list[KeyView]:
    team_keys = await team_store(request).list_keys(team_id)
    return [
        KeyView(key_id=key.key_id, prefix=key.prefix, rpm=key.rpm, created_at=key.created_at, revoked_at=key.revoked_at)
        for key in team_keys
    ]


@router.post("/{team_id}/keys", status_code=201)
async def add_key(request: Request, _: AdminOnly, team_id: uuid.UUID, new_key: NewKeyInput) -> CreatedKeyView:
    try:
        issued_key = await team_store(request).add_key(team_id, new_key.rpm or get_settings().default_rpm)
    except asyncpg.ForeignKeyViolationError as error:
        raise HTTPException(404, "No such team") from error
    return CreatedKeyView(key_id=issued_key.key_id, api_key=issued_key.plain_key)


@router.delete("/{team_id}/keys/{key_id}", status_code=204)
async def revoke_key(request: Request, _: AdminOnly, team_id: uuid.UUID, key_id: uuid.UUID) -> None:
    not_found_unless(await team_store(request).revoke_key(team_id, key_id))
