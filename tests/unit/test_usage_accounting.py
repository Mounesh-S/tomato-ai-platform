from gateway.limits.token_usage import estimate_prompt_tokens
from gateway.limits.usage_accounting import UsageAccounting
from tests.unit.helpers import make_model

CHEAP = make_model("cheap", "alpha", usd_per_million=1.0)
PRICEY = make_model("pricey", "beta", usd_per_million=50.0)
CHAT_BODY = {"model": "auto", "messages": [{"role": "user", "content": "hi there"}]}


def make_accounting() -> UsageAccounting:
    # Only the price maths is tested here; nothing reaches Redis or Postgres.
    return UsageAccounting(None, None, None, 1.0, 1000, 4000)  # type: ignore[arg-type]


def test_the_hold_is_priced_at_the_model_planned_first_not_the_priciest_fallback() -> None:
    spend_hold = make_accounting().spend_hold(CHAT_BODY, [CHEAP, PRICEY])
    prompt_tokens = estimate_prompt_tokens(CHAT_BODY)

    assert spend_hold.prompt_tokens == prompt_tokens
    assert spend_hold.prompt_micro_inr == CHEAP.cost_micro_inr(prompt_tokens, 0, 1.0)
    assert spend_hold.worst_case_micro_inr == CHEAP.cost_micro_inr(prompt_tokens, 1000, 1.0)


def test_each_requested_choice_counts_and_max_tokens_is_capped_per_choice() -> None:
    spend_hold = make_accounting().spend_hold({**CHAT_BODY, "n": 3, "max_tokens": 10_000}, [CHEAP])

    assert spend_hold.worst_case_tokens == spend_hold.prompt_tokens + 3 * 4000
