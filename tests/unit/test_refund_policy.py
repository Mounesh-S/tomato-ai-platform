import pytest

from refund_agent.refund_policy import OrderFacts, RefundReason, check_eligibility


def order(
    total_paise: int = 249_900,
    delivered_days_ago: int | None = 3,
    status: str = "delivered",
    delivery_delay_days: int = 0,
    already_refunded: bool = False,
) -> OrderFacts:
    return OrderFacts("1042", status, total_paise, delivered_days_ago, delivery_delay_days, already_refunded)


def test_damaged_recent_order_is_refunded_in_full() -> None:
    eligibility = check_eligibility(order(), RefundReason.DAMAGED)
    assert eligibility.eligible
    assert not eligibility.needs_human
    assert eligibility.amount_paise == 249_900


def test_over_5000_rupees_needs_a_human() -> None:
    eligibility = check_eligibility(order(total_paise=3_299_900), RefundReason.DAMAGED)
    assert eligibility.eligible
    assert eligibility.needs_human


@pytest.mark.parametrize(
    ("facts", "reason", "rule_part"),
    [
        (order(already_refunded=True), RefundReason.DAMAGED, "already been refunded"),
        (order(status="in_transit", delivered_days_ago=None), RefundReason.DAMAGED, "in transit"),
        (order(delivered_days_ago=40), RefundReason.DAMAGED, "30-day window"),
        (order(delivered_days_ago=10), RefundReason.CHANGED_MIND, "7-day window"),
        (order(delivery_delay_days=1), RefundReason.LATE_DELIVERY, "3 days late"),
    ],
)
def test_refusals_say_which_rule(facts: OrderFacts, reason: RefundReason, rule_part: str) -> None:
    eligibility = check_eligibility(facts, reason)
    assert not eligibility.eligible
    assert rule_part in eligibility.rule


def test_late_by_enough_days_is_eligible() -> None:
    assert check_eligibility(order(delivery_delay_days=6), RefundReason.LATE_DELIVERY).eligible
