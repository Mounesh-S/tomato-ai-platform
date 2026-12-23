from gateway.routing.latency import LatencyKind, LatencyTracker
from gateway.routing.route_planner import RoutePlanner
from gateway.routing.strategies import ROUTING_STRATEGIES
from tests.unit.helpers import make_model, make_route
from tomato_common.routing_names import ROUTING_STRATEGY_NAMES

CHEAP = make_model("cheap", "alpha", usd_per_million=0.1, quality_score=40)
MIDDLE = make_model("middle", "beta", usd_per_million=1.0, quality_score=70)
SMART = make_model("smart", "gamma", usd_per_million=5.0, quality_score=95)
ALL_MODELS = [SMART, MIDDLE, CHEAP]


def planned_ids(planner: RoutePlanner, requested: str, strategy: str, candidates: tuple[str, ...] = ()) -> list[str]:
    route = make_route(strategy=strategy, candidate_models=candidates)
    return [model.id for model in planner.plan_models(requested, route, stream=False)]


def test_cheapest_and_best_quality_order() -> None:
    planner = RoutePlanner(ALL_MODELS, LatencyTracker())
    assert planned_ids(planner, "auto", "cheapest") == ["cheap", "middle", "smart"]
    assert planned_ids(planner, "auto", "best_quality") == ["smart", "middle", "cheap"]


def test_fastest_uses_measured_latency() -> None:
    latency_tracker = LatencyTracker()
    latency_tracker.record_latency(LatencyKind.FULL_ANSWER, "smart", 0.2)
    latency_tracker.record_latency(LatencyKind.FULL_ANSWER, "cheap", 3.0)
    planner = RoutePlanner(ALL_MODELS, latency_tracker)
    # "middle" is unmeasured (1 s), so it sits between the two measured models.
    assert planned_ids(planner, "auto", "fastest") == ["smart", "middle", "cheap"]


def test_known_model_goes_first_and_unknown_follows_policy() -> None:
    planner = RoutePlanner(ALL_MODELS, LatencyTracker())
    assert planned_ids(planner, "smart", "cheapest") == ["smart", "cheap", "middle"]
    assert planned_ids(planner, "gpt-unknown", "cheapest") == ["cheap", "middle", "smart"]


def test_route_candidates_first_then_other_models_as_fallback() -> None:
    planner = RoutePlanner(ALL_MODELS, LatencyTracker())
    assert planned_ids(planner, "auto", "cheapest", candidates=("smart", "middle")) == ["middle", "smart", "cheap"]


def test_fallback_outside_the_route_tries_the_quickest_model_first() -> None:
    latency_tracker = LatencyTracker()
    latency_tracker.record_latency(LatencyKind.FULL_ANSWER, "smart", 25.0)
    planner = RoutePlanner(ALL_MODELS, latency_tracker)
    # The team wants the best model; once it fails, the slow "smart" model is the last resort.
    assert planned_ids(planner, "auto", "best_quality", candidates=("middle",)) == ["middle", "cheap", "smart"]


def test_unknown_strategy_falls_back_to_cheapest() -> None:
    planner = RoutePlanner(ALL_MODELS, LatencyTracker())
    assert planned_ids(planner, "auto", "no-such-strategy") == ["cheap", "middle", "smart"]


def test_shared_strategy_names_match_the_gateway_registry() -> None:
    assert set(ROUTING_STRATEGY_NAMES) == set(ROUTING_STRATEGIES)
