import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request

from tomato_common.api_keys import hash_api_key, key_from_authorization_header

FIND_TEAM_BY_KEY_HASH = """
SELECT t.id, t.name FROM api_keys k JOIN teams t ON t.id = k.team_id
WHERE k.key_hash = $1 AND k.revoked_at IS NULL
"""


@dataclass(frozen=True, slots=True)
class CallingTeam:
    team_id: uuid.UUID
    name: str


async def find_calling_team(request: Request, authorization: Annotated[str | None, Header()] = None) -> CallingTeam:
    # A team key only ever reaches its own team's data.
    plain_key = key_from_authorization_header(authorization)
    postgres_pool = request.app.state.connections.postgres_pool
    team_row = await postgres_pool.fetchrow(FIND_TEAM_BY_KEY_HASH, hash_api_key(plain_key)) if plain_key else None
    if team_row is None:
        raise HTTPException(401, "Invalid or missing API key", {"WWW-Authenticate": "Bearer"})
    return CallingTeam(team_id=team_row["id"], name=team_row["name"])


TeamFromKey = Annotated[CallingTeam, Depends(find_calling_team)]
