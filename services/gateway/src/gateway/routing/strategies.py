from collections.abc import Callable

from gateway.routing.latency import LatencyKind, LatencyTracker
from tomato_common.provider_catalog import ModelConfig

# Lower score = tried first.
ModelScore = Callable[[ModelConfig], float]
StrategyBuilder = Callable[[LatencyTracker, LatencyKind], ModelScore]

# A new strategy = one new line here; route rows name it in their "strategy" column.
ROUTING_STRATEGIES: dict[str, StrategyBuilder] = {
    "cheapest": lambda latency_tracker, latency_kind: lambda model: model.blended_usd_per_million,
    "best_quality": lambda latency_tracker, latency_kind: lambda model: -model.quality_score,
    "fastest": lambda latency_tracker, latency_kind: (
        lambda model: latency_tracker.estimated_latency_s(latency_kind, model.id)
    ),
}
DEFAULT_STRATEGY = "cheapest"


def score_for_strategy(strategy: str, latency_tracker: LatencyTracker, latency_kind: LatencyKind) -> ModelScore:
    build_score = ROUTING_STRATEGIES.get(strategy, ROUTING_STRATEGIES[DEFAULT_STRATEGY])
    return build_score(latency_tracker, latency_kind)
