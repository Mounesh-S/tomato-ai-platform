from gateway.routing.latency import LatencyKind, LatencyTracker
from gateway.routing.strategies import score_for_strategy
from gateway.team_lookup import RoutePolicy
from tomato_common.provider_catalog import ModelConfig


class RoutePlanner:
    # Turns (requested model, team route) into the ordered list of models to try.
    def __init__(self, enabled_models: list[ModelConfig], latency_tracker: LatencyTracker) -> None:
        self._enabled_models = enabled_models
        self._latency_tracker = latency_tracker

    def plan_models(self, requested_model: str, route: RoutePolicy, *, stream: bool) -> list[ModelConfig]:
        latency_kind = LatencyKind.FIRST_CHUNK if stream else LatencyKind.FULL_ANSWER
        model_score = score_for_strategy(route.strategy, self._latency_tracker, latency_kind)
        in_route = [
            model for model in self._enabled_models if not route.candidate_models or model.id in route.candidate_models
        ]
        # Equal scores (e.g. models not timed yet) go cheapest first.
        planned_models = sorted(in_route, key=lambda model: (model_score(model), model.blended_usd_per_million))

        # A known model name goes first; unknown names and "auto" follow the route's strategy.
        requested = next((model for model in self._enabled_models if model.id == requested_model), None)
        if requested is not None:
            planned_models = [requested, *(model for model in planned_models if model.id != requested.id)]

        # Outside the team's list, any working model beats a failed request, and the quickest one beats a slow one.
        fastest_first = score_for_strategy("fastest", self._latency_tracker, latency_kind)
        outside_route = sorted(
            (model for model in self._enabled_models if model not in planned_models),
            key=lambda model: (fastest_first(model), model.blended_usd_per_million),
        )
        return planned_models + outside_route
