from dataclasses import dataclass
from enum import StrEnum

REFUND_WINDOW_DAYS = 30
CHANGED_MIND_WINDOW_DAYS = 7
LATE_DELIVERY_MIN_DAYS = 3
# Above ₹5,000 a person must approve; the agent can only hand it over.
HUMAN_APPROVAL_ABOVE_PAISE = 500_000


class RefundReason(StrEnum):
    DAMAGED = "damaged"
    WRONG_ITEM = "wrong_item"
    NOT_WORKING = "not_working"
    LATE_DELIVERY = "late_delivery"
    CHANGED_MIND = "changed_mind"


@dataclass(frozen=True, slots=True)
class OrderFacts:
    order_id: str
    status: str
    total_paise: int
    delivered_days_ago: int | None
    delivery_delay_days: int
    already_refunded: bool


@dataclass(frozen=True, slots=True)
class Eligibility:
    eligible: bool
    needs_human: bool
    amount_paise: int
    rule: str


def check_eligibility(order: OrderFacts, reason: RefundReason) -> Eligibility:
    # The model never decides money: it asks, and these rules answer.
    def refused(rule: str) -> Eligibility:
        return Eligibility(eligible=False, needs_human=False, amount_paise=0, rule=rule)

    if order.already_refunded:
        return refused("this order has already been refunded")
    if order.status != "delivered" or order.delivered_days_ago is None:
        return refused(f"the order is {order.status.replace('_', ' ')}, refunds start after delivery")
    window_days = CHANGED_MIND_WINDOW_DAYS if reason is RefundReason.CHANGED_MIND else REFUND_WINDOW_DAYS
    if order.delivered_days_ago > window_days:
        return refused(f"delivered {order.delivered_days_ago} days ago, past the {window_days}-day window for {reason}")
    if reason is RefundReason.LATE_DELIVERY and order.delivery_delay_days < LATE_DELIVERY_MIN_DAYS:
        return refused(f"late by {order.delivery_delay_days} days; refunds start at {LATE_DELIVERY_MIN_DAYS} days late")
    needs_human = order.total_paise > HUMAN_APPROVAL_ABOVE_PAISE
    rule = "over ₹5,000: needs human approval" if needs_human else f"eligible: {reason} within the window"
    return Eligibility(eligible=True, needs_human=needs_human, amount_paise=order.total_paise, rule=rule)
