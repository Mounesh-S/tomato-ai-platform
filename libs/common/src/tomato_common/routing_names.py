# Names shared by the gateway (which routes) and the control plane (which validates and reports).
ROUTING_STRATEGY_NAMES = ("cheapest", "fastest", "best_quality")


def breaker_state_key(model_id: str) -> str:
    return f"breaker:{model_id}:state"
