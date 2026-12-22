import datetime
import uuid
from typing import Annotated, Any, Literal

import asyncpg
import orjson
from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_plane.team_auth import TeamFromKey
from tomato_common.provider_catalog import get_provider_catalog

router = APIRouter(prefix="/api/prompts")

PROMPT_NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
LABEL_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
FIRST_LABEL = "production"
# Settings a prompt version may fix; anything else stays the caller's choice.
ALLOWED_PARAMS = frozenset(
    {
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "stop",
        "seed",
        "response_format",
        "reasoning_effort",
    }
)

UPSERT_PROMPT = """
INSERT INTO prompts (team_id, name) VALUES ($1, $2)
ON CONFLICT (team_id, name) DO UPDATE SET name = EXCLUDED.name
RETURNING id
"""
NEXT_VERSION = "SELECT COALESCE(MAX(version), 0) + 1 FROM prompt_versions WHERE prompt_id = $1"
INSERT_VERSION = """
INSERT INTO prompt_versions (prompt_id, version, messages, model, params, note)
VALUES ($1, $2, $3::jsonb, $4, $5::jsonb, $6) RETURNING id
"""
SET_LABEL = """
INSERT INTO prompt_labels (prompt_id, label, version_id)
SELECT p.id, $3, v.id FROM prompts p JOIN prompt_versions v ON v.prompt_id = p.id
WHERE p.team_id = $1 AND p.name = $2 AND v.version = $4
ON CONFLICT (prompt_id, label) DO UPDATE SET version_id = EXCLUDED.version_id, updated_at = now()
RETURNING prompt_id
"""
LIST_PROMPTS = """
SELECT p.name,
       (SELECT max(v.version) FROM prompt_versions v WHERE v.prompt_id = p.id) AS latest_version,
       (SELECT json_object_agg(l.label, v.version) FROM prompt_labels l
        JOIN prompt_versions v ON v.id = l.version_id WHERE l.prompt_id = p.id) AS labels
FROM prompts p WHERE p.team_id = $1 ORDER BY p.name
"""
PROMPT_VERSIONS = """
SELECT v.version, v.messages, v.model, v.params, v.note, v.created_at
FROM prompt_versions v JOIN prompts p ON p.id = v.prompt_id
WHERE p.team_id = $1 AND p.name = $2 ORDER BY v.version
"""
PROMPT_LABELS = """
SELECT l.label, v.version FROM prompt_labels l
JOIN prompt_versions v ON v.id = l.version_id JOIN prompts p ON p.id = l.prompt_id
WHERE p.team_id = $1 AND p.name = $2
"""

PromptName = Annotated[str, Path(pattern=PROMPT_NAME_PATTERN)]


class PromptMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=100_000)


class NewPromptVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[PromptMessage] = Field(min_length=1, max_length=50)
    model: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("model")
    @classmethod
    def model_is_known(cls, model: str | None) -> str | None:
        # "auto" (or no model) means the route's policy picks the model.
        if model in (None, "auto"):
            return None
        if model not in get_provider_catalog().models:
            raise ValueError(f"unknown model '{model}'")
        return model

    @field_validator("params")
    @classmethod
    def params_are_allowed(cls, params: dict[str, Any]) -> dict[str, Any]:
        unknown_params = params.keys() - ALLOWED_PARAMS
        if unknown_params:
            raise ValueError(f"params not allowed in a prompt: {sorted(unknown_params)}")
        return params


class LabelMove(BaseModel):
    version: int = Field(gt=0)


class CreatedVersion(BaseModel):
    name: str
    version: int
    labels: dict[str, int]


class PromptSummary(BaseModel):
    name: str
    latest_version: int | None
    labels: dict[str, int]


class PromptVersionView(BaseModel):
    version: int
    messages: list[dict[str, Any]]
    model: str | None
    params: dict[str, Any]
    note: str | None
    created_at: datetime.datetime


class PromptDetail(BaseModel):
    name: str
    labels: dict[str, int]
    versions: list[PromptVersionView]


class PromptStore:
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def add_version(self, team_id: uuid.UUID, name: str, new_version: NewPromptVersion) -> int:
        async with self._postgres_pool.acquire() as connection, connection.transaction():
            # The upsert locks the prompt row, so two saves at once still get different version numbers.
            prompt_id = await connection.fetchval(UPSERT_PROMPT, team_id, name)
            version: int = await connection.fetchval(NEXT_VERSION, prompt_id)
            await connection.fetchval(
                INSERT_VERSION,
                prompt_id,
                version,
                orjson.dumps([message.model_dump() for message in new_version.messages]).decode(),
                new_version.model,
                orjson.dumps(new_version.params).decode(),
                new_version.note,
            )
            if version == 1:
                # The first version goes live at once; later ones wait to be promoted.
                await connection.fetchval(SET_LABEL, team_id, name, FIRST_LABEL, version)
        return version

    async def move_label(self, team_id: uuid.UUID, name: str, label: str, version: int) -> bool:
        return await self._postgres_pool.fetchval(SET_LABEL, team_id, name, label, version) is not None

    async def list_prompts(self, team_id: uuid.UUID) -> list[PromptSummary]:
        prompt_rows = await self._postgres_pool.fetch(LIST_PROMPTS, team_id)
        return [
            PromptSummary(
                name=prompt_row["name"],
                latest_version=prompt_row["latest_version"],
                labels=orjson.loads(prompt_row["labels"]) if prompt_row["labels"] else {},
            )
            for prompt_row in prompt_rows
        ]

    async def labels(self, team_id: uuid.UUID, name: str) -> dict[str, int]:
        label_rows = await self._postgres_pool.fetch(PROMPT_LABELS, team_id, name)
        return {label_row["label"]: label_row["version"] for label_row in label_rows}

    async def prompt_detail(self, team_id: uuid.UUID, name: str) -> PromptDetail | None:
        version_rows = await self._postgres_pool.fetch(PROMPT_VERSIONS, team_id, name)
        if not version_rows:
            return None
        versions = [
            PromptVersionView(
                version=version_row["version"],
                messages=orjson.loads(version_row["messages"]),
                model=version_row["model"],
                params=orjson.loads(version_row["params"]),
                note=version_row["note"],
                created_at=version_row["created_at"],
            )
            for version_row in version_rows
        ]
        return PromptDetail(name=name, labels=await self.labels(team_id, name), versions=versions)


def prompt_store(request: Request) -> PromptStore:
    return PromptStore(request.app.state.connections.postgres_pool)


@router.post("/{name}/versions", status_code=201)
async def add_prompt_version(
    request: Request, team: TeamFromKey, name: PromptName, new_version: NewPromptVersion
) -> CreatedVersion:
    store = prompt_store(request)
    version = await store.add_version(team.team_id, name, new_version)
    return CreatedVersion(name=name, version=version, labels=await store.labels(team.team_id, name))


@router.get("")
async def list_prompts(request: Request, team: TeamFromKey) -> list[PromptSummary]:
    return await prompt_store(request).list_prompts(team.team_id)


@router.get("/{name}")
async def get_prompt(request: Request, team: TeamFromKey, name: PromptName) -> PromptDetail:
    prompt_detail = await prompt_store(request).prompt_detail(team.team_id, name)
    if prompt_detail is None:
        raise HTTPException(404, f"No prompt named '{name}'")
    return prompt_detail


@router.put("/{name}/labels/{label}")
async def move_prompt_label(
    request: Request,
    team: TeamFromKey,
    name: PromptName,
    label: Annotated[str, Path(pattern=LABEL_PATTERN)],
    label_move: LabelMove,
) -> CreatedVersion:
    # Promote without a deploy: gateways see the moved label within one config poll.
    store = prompt_store(request)
    if not await store.move_label(team.team_id, name, label, label_move.version):
        raise HTTPException(404, f"No version {label_move.version} of prompt '{name}'")
    return CreatedVersion(name=name, version=label_move.version, labels=await store.labels(team.team_id, name))
