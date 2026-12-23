from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

from control_plane.admin_auth import AdminSessions
from control_plane.admin_teams import NewTeamInput, RouteInput, TeamLimitsInput
from tomato_common.provider_catalog import get_provider_catalog
from tomato_common.settings import get_settings

NOW = 1_000_000.0
REPO_CATALOG = Path(__file__).parents[2] / "config" / "providers.yaml"


@pytest.fixture
def repo_catalog(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Route checks read the real model list from the repo instead of the container path.
    monkeypatch.setenv("PROVIDERS_FILE", str(REPO_CATALOG))
    get_settings.cache_clear()
    get_provider_catalog.cache_clear()
    yield
    get_settings.cache_clear()
    get_provider_catalog.cache_clear()


ROUTE = {"strategy": "fastest", "timeout_ms": 30_000, "max_retries": 1, "cache_enabled": True}


def test_session_is_valid_until_it_expires() -> None:
    sessions = AdminSessions("correct horse", ttl_s=60)
    token = sessions.issue(NOW)
    assert sessions.is_valid(token, NOW + 59)
    assert not sessions.is_valid(token, NOW + 61)


@pytest.mark.parametrize("token", ["", "abc", "1.2.3", "9999999999.forged", None])
def test_forged_or_broken_tokens_are_refused(token: str | None) -> None:
    assert not AdminSessions("correct horse", ttl_s=60).is_valid(token, NOW)


def test_changing_the_password_ends_old_sessions() -> None:
    token = AdminSessions("old password", ttl_s=60).issue(NOW)
    assert not AdminSessions("new password", ttl_s=60).is_valid(token, NOW)


def test_tampered_expiry_is_refused() -> None:
    sessions = AdminSessions("correct horse", ttl_s=60)
    _, signature = sessions.issue(NOW).split(".")
    assert not sessions.is_valid(f"{int(NOW) + 999_999}.{signature}", NOW)


def test_console_is_off_without_a_password() -> None:
    sessions = AdminSessions("", ttl_s=60)
    assert not sessions.enabled
    assert not sessions.password_matches("")
    assert not sessions.is_valid(sessions.issue(NOW), NOW)


def test_password_check() -> None:
    sessions = AdminSessions("correct horse", ttl_s=60)
    assert sessions.password_matches("correct horse")
    assert not sessions.password_matches("correct hors")


def test_limits_clean_topics_and_convert_rupees() -> None:
    limits = TeamLimitsInput(budget_inr=12.345, blocked_topics=[" Crypto ", "crypto", "", "Betting"]).as_limits()
    assert limits.budget_paise == 1234
    assert limits.blocked_topics == ("betting", "crypto")
    assert TeamLimitsInput().as_limits().budget_paise is None


@pytest.mark.usefixtures("repo_catalog")
def test_route_rejects_unknown_strategy_and_models() -> None:
    with pytest.raises(ValidationError, match="strategy must be one of"):
        RouteInput(**{**ROUTE, "strategy": "random"}, cache_threshold=0.92, cache_ttl_s=60)
    with pytest.raises(ValidationError, match="unknown models"):
        RouteInput(**ROUTE, candidates=["no-such-model"], cache_threshold=0.92, cache_ttl_s=60)


@pytest.mark.usefixtures("repo_catalog")
def test_route_keeps_candidate_order_without_repeats() -> None:
    route = RouteInput(
        **ROUTE,
        candidates=["groq/gpt-oss-120b", "gemini-3.5-flash-lite", "groq/gpt-oss-120b"],
        cache_threshold=0.92,
        cache_ttl_s=60,
    )
    assert route.as_route().candidates == ("groq/gpt-oss-120b", "gemini-3.5-flash-lite")


def test_team_names_are_plain_text() -> None:
    with pytest.raises(ValidationError):
        NewTeamInput(name="<script>")


def test_logging_out_ends_sessions_issued_before_it_but_not_after() -> None:
    sessions = AdminSessions("correct horse", ttl_s=60)
    old_token = sessions.issue(NOW)
    signed_out_at_ms = int((NOW + 1) * 1000)
    new_token = sessions.issue(NOW + 2)

    assert not sessions.is_valid(old_token, NOW + 3, signed_out_at_ms)
    assert sessions.is_valid(new_token, NOW + 3, signed_out_at_ms)
