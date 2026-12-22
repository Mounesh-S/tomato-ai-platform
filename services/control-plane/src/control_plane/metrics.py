from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from control_plane.team_auth import TeamFromKey

router = APIRouter(prefix="/api/metrics")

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
    team: TeamFromKey,
    window_minutes: Annotated[int, Query(ge=1, le=43_200)] = 60,
) -> CacheStats:
    counts = await request.app.state.connections.postgres_pool.fetchrow(TEAM_CACHE_COUNTS, team.team_id, window_minutes)
    hits = counts["exact_hits"] + counts["semantic_hits"]
    return CacheStats(
        team=team.name,
        window_minutes=window_minutes,
        cacheable_requests=counts["cacheable_requests"],
        exact_hits=counts["exact_hits"],
        semantic_hits=counts["semantic_hits"],
        hit_rate=round(hits / counts["cacheable_requests"], 4) if counts["cacheable_requests"] else 0.0,
    )
