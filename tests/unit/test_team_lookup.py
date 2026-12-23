import pytest

from gateway.errors import GatewayError
from gateway.team_lookup import TeamLookup
from tomato_common.api_keys import generate_api_key


class EmptyKeyTable:
    def __init__(self) -> None:
        self.queries = 0

    async def fetchrow(self, query: str, key_hash: bytes) -> None:
        self.queries += 1


def make_lookup(key_table: EmptyKeyTable) -> TeamLookup:
    return TeamLookup(key_table, default_rpm=60, cache_ttl_s=60)  # type: ignore[arg-type]


@pytest.mark.parametrize("plain_key", ["hello", "tmt_short", "sk-" + "a" * 48, "tmt_" + "!" * 43])
async def test_keys_that_could_never_be_ours_are_refused_without_a_database_query(plain_key: str) -> None:
    key_table = EmptyKeyTable()
    with pytest.raises(GatewayError) as refused:
        await make_lookup(key_table).find_team_by_api_key(f"Bearer {plain_key}")
    assert refused.value.status_code == 401
    assert key_table.queries == 0


async def test_an_unknown_key_reaches_the_database_once_then_is_remembered() -> None:
    key_table, unknown_key = EmptyKeyTable(), generate_api_key().plain_key
    lookup = make_lookup(key_table)
    for _ in range(3):
        with pytest.raises(GatewayError):
            await lookup.find_team_by_api_key(f"Bearer {unknown_key}")
    assert key_table.queries == 1
