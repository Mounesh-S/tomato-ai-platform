from gateway.errors import GatewayError
from gateway.team_lookup import RoutePolicy
from tomato_common.provider_catalog import ModelConfig, ProviderCatalog


class ModelSelector:
    def __init__(self, provider_catalog: ProviderCatalog) -> None:
        self._enabled_models = {model.id: model for model in provider_catalog.enabled_models()}

    def choose_model(self, requested_model: str, route: RoutePolicy) -> ModelConfig:
        known_model = self._enabled_models.get(requested_model)
        if known_model is not None:
            return known_model
        # Unknown names and "auto" follow the team's route policy.
        route_models = [
            self._enabled_models[model_id] for model_id in route.candidate_models if model_id in self._enabled_models
        ]
        allowed_models = route_models or list(self._enabled_models.values())
        if not allowed_models:
            raise GatewayError(503, "no_provider_available", "No provider is configured to serve this request")
        return min(allowed_models, key=lambda model: model.blended_usd_per_million)
