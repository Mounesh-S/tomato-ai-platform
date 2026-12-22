from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel

from tomato_common.api_keys import hash_api_key, key_from_authorization_header

router = APIRouter(prefix="/api/metrics")

FIND_TEAM_BY_KEY_HASH = """
SELECT t.id, t.name FROM api_keys k JOIN teams t ON t.id = k.team_id
WHERE k.key_hash = $1 AND k.revoked_at IS NULL
"""
# Hit rate counts only requests that could use the cache (no tools, no personal data, cache on).
TEAM_CACHE_COUNTS = """
SELECT count(*) FILTER (WHERE cache_result IS NOT NULL) AS cacheable_requests,
       count(*) FILTER (WHERE cache_result = 'exact_hit') AS exact_hits,
       count(*) FILTER (WHERE cache_result = 'semantic_hit') AS semantic_hits
FROM traces WHERE team_id = $1 AND started_at >= now() - make_interval(mins => $2)
"""


class CacheStats(BaseModel):
    team: str
    window_minutes: int
    cacheable_requests: int
    exact_hits: int
    semantic_hits: int
    hit_rate: float


@router.get("/cache")
async def get_cache_stats(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    window_minutes: Annotated[int, Query(ge=1, le=43_200)] = 60,
) -> CacheStats:
    # A team key shows only its own team's numbers.
    plain_key = key_from_authorization_header(authorization)
    postgres_pool = request.app.state.connections.postgres_pool
    team_row = await postgres_pool.fetchrow(FIND_TEAM_BY_KEY_HASH, hash_api_key(plain_key)) if plain_key else None
    if team_row is None:
        raise HTTPException(401, "Invalid or missing API key", {"WWW-Authenticate": "Bearer"})
    counts = await postgres_pool.fetchrow(TEAM_CACHE_COUNTS, team_row["id"], window_minutes)
    hits = counts["exact_hits"] + counts["semantic_hits"]
    return CacheStats(
        team=team_row["name"],
        window_minutes=window_minutes,
        cacheable_requests=counts["cacheable_requests"],
        exact_hits=counts["exact_hits"],
        semantic_hits=counts["semantic_hits"],
        hit_rate=round(hits / counts["cacheable_requests"], 4) if counts["cacheable_requests"] else 0.0,
    )
