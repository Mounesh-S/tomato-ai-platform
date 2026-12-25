# Names shared by the gateway (which routes and spends) and the control plane (which validates and reports).
import datetime

ROUTING_STRATEGY_NAMES = ("cheapest", "fastest", "best_quality")


def breaker_state_key(model_id: str) -> str:
    return f"breaker:{model_id}:state"


def utc_day() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")


def platform_spend_key(day: str) -> str:
    return f"platform-spend:{day}"
