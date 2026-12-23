import dataclasses

import pytest

from gateway.errors import GatewayError
from gateway.routing.route_experiment import ExperimentArm, RouteExperiment
from gateway.team_lookup import TeamContext
from tests.unit.helpers import make_route, make_team

USERS = [f"user-{number}" for number in range(4000)]


def team_with_test(variant_percent: int, salt: str = "2026-12-23T10:00:00") -> TeamContext:
    routes = {"default": make_route(), "fast": dataclasses.replace(make_route(strategy="fastest"), name="fast")}
    return dataclasses.replace(make_team(), routes=routes, experiment=RouteExperiment("fast", variant_percent, salt))


def variant_share(experiment: RouteExperiment) -> float:
    return sum(experiment.arm_for(user) is ExperimentArm.VARIANT for user in USERS) / len(USERS)


def test_the_split_follows_the_percentage() -> None:
    assert variant_share(RouteExperiment("fast", 20, "salt")) == pytest.approx(0.20, abs=0.02)
    assert variant_share(RouteExperiment("fast", 50, "salt")) == pytest.approx(0.50, abs=0.03)


def test_a_user_always_lands_on_the_same_side() -> None:
    experiment = RouteExperiment("fast", 30, "salt")
    assert [experiment.arm_for(user) for user in USERS] == [experiment.arm_for(user) for user in USERS]


def test_raising_the_percentage_only_moves_users_into_the_variant() -> None:
    before, after = RouteExperiment("fast", 20, "salt"), RouteExperiment("fast", 40, "salt")
    moved_back = [
        user
        for user in USERS
        if before.arm_for(user) is ExperimentArm.VARIANT and after.arm_for(user) is ExperimentArm.CONTROL
    ]
    assert moved_back == []


def test_a_new_test_reshuffles_users() -> None:
    first, second = RouteExperiment("fast", 50, "first test"), RouteExperiment("fast", 50, "second test")
    changed = sum(first.arm_for(user) is not second.arm_for(user) for user in USERS) / len(USERS)
    assert changed == pytest.approx(0.5, abs=0.05)


def test_unnamed_traffic_is_split_between_default_and_variant() -> None:
    team = team_with_test(50)
    chosen = {team.choose_route(None, user) for user in USERS[:200]}
    assert {(route.name, arm) for route, arm in chosen} == {
        ("default", ExperimentArm.CONTROL),
        ("fast", ExperimentArm.VARIANT),
    }


def test_a_route_the_client_names_skips_the_test() -> None:
    route, arm = team_with_test(99).choose_route("default", "user-1")
    assert (route.name, arm) == ("default", None)
    with pytest.raises(GatewayError):
        team_with_test(50).choose_route("missing", "user-1")


def test_no_test_or_a_deleted_variant_route_means_the_default() -> None:
    no_test = dataclasses.replace(make_team(), routes={"default": make_route()})
    assert no_test.choose_route(None, "user-1") == (no_test.routes["default"], None)
    lost_variant = dataclasses.replace(team_with_test(99), routes={"default": make_route()})
    assert lost_variant.choose_route(None, "user-1") == (lost_variant.routes["default"], None)
