import re
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from refund_agent.refund_policy import RefundReason, check_eligibility
from refund_agent.shop_store import ShopStore, rupees

ORDER_ID_PATTERN = r"^\d{3,10}$"
ORDER_SUMMARY_FIELDS = ("status", "total_inr", "delivered_days_ago", "delivery_delay_days", "items")
PHONE_DIGITS = 10
# The first run of digits, spaces and dashes; models sometimes add words around the number.
PHONE_NUMBER = re.compile(r"\d[\d\s-]{8,}\d")

ToolResult = dict[str, Any]


class OrderArguments(BaseModel):
    order_id: str = Field(pattern=ORDER_ID_PATTERN, description="The order number, digits only")


class PhoneArguments(BaseModel):
    phone: str = Field(min_length=10, max_length=100, description="The customer's mobile number")


class RefundArguments(OrderArguments):
    reason: RefundReason = Field(description="Why the customer wants a refund")


class EscalationArguments(OrderArguments):
    reason: str = Field(min_length=3, max_length=500, description="What the human should look at")


class AgentTool(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def arguments_model(self) -> type[BaseModel]: ...

    async def run(self, arguments: Any) -> ToolResult: ...  # noqa: ANN401 - each tool's own arguments model


class LookupOrder:
    name = "lookup_order"
    description = "Get an order's items, status, delivery and customer details."
    arguments_model = OrderArguments

    def __init__(self, shop_store: ShopStore) -> None:
        self._shop_store = shop_store

    async def run(self, arguments: OrderArguments) -> ToolResult:
        order = await self._shop_store.find_order(arguments.order_id)
        return order.details if order else {"error": f"no order {arguments.order_id}"}


class ListCustomerOrders:
    name = "list_customer_orders"
    description = "List a customer's recent orders by their mobile number, when they don't know the order id."
    arguments_model = PhoneArguments

    def __init__(self, shop_store: ShopStore) -> None:
        self._shop_store = shop_store

    async def run(self, arguments: PhoneArguments) -> ToolResult:
        number = PHONE_NUMBER.search(arguments.phone)
        if number is None:
            return {"error": "no phone number found; ask the customer for it"}
        # "+91 98765 43210" and "9876543210" are the same number.
        phone_digits = re.sub(r"\D", "", number.group())[-PHONE_DIGITS:]
        orders = await self._shop_store.customer_orders(phone_digits)
        return {"orders": orders} if orders else {"error": "no customer with that phone number"}


class CheckRefundEligibility:
    name = "check_refund_eligibility"
    description = "Check whether an order can be refunded for a reason, and whether a human must approve it."
    arguments_model = RefundArguments

    def __init__(self, shop_store: ShopStore) -> None:
        self._shop_store = shop_store

    async def run(self, arguments: RefundArguments) -> ToolResult:
        order = await self._shop_store.find_order(arguments.order_id)
        if order is None:
            return {"error": f"no order {arguments.order_id}"}
        eligibility = check_eligibility(order.facts, arguments.reason)
        # The order summary comes along, so the model needs no separate lookup first.
        return {
            "order": {key: order.details[key] for key in ORDER_SUMMARY_FIELDS},
            "eligible": eligibility.eligible,
            "needs_human_approval": eligibility.needs_human,
            "refund_inr": rupees(eligibility.amount_paise),
            "rule": eligibility.rule,
        }


class IssueRefund:
    name = "issue_refund"
    description = "Refund an eligible order in full. Refuses if not eligible or if a human must approve it."
    arguments_model = RefundArguments

    def __init__(self, shop_store: ShopStore) -> None:
        self._shop_store = shop_store

    async def run(self, arguments: RefundArguments) -> ToolResult:
        order = await self._shop_store.find_order(arguments.order_id)
        if order is None:
            return {"error": f"no order {arguments.order_id}"}
        # Checked again here, whatever the model believes: the rules guard the money, not the prompt.
        eligibility = check_eligibility(order.facts, arguments.reason)
        if not eligibility.eligible:
            return {"refunded": False, "rule": eligibility.rule}
        if eligibility.needs_human:
            return {"refunded": False, "rule": eligibility.rule, "next_step": "call escalate_to_human"}
        refund_id = await self._shop_store.record_refund(
            order.facts.order_id, eligibility.amount_paise, arguments.reason
        )
        if refund_id is None:
            return {"refunded": False, "rule": "this order has already been refunded"}
        return {"refunded": True, "refund_id": str(refund_id), "refund_inr": rupees(eligibility.amount_paise)}


class EscalateToHuman:
    name = "escalate_to_human"
    description = "Hand the case to a human agent, e.g. refunds over ₹5,000 or anything unclear."
    arguments_model = EscalationArguments

    def __init__(self, shop_store: ShopStore) -> None:
        self._shop_store = shop_store

    async def run(self, arguments: EscalationArguments) -> ToolResult:
        if await self._shop_store.find_order(arguments.order_id) is None:
            return {"error": f"no order {arguments.order_id}"}
        ticket_id, is_new = await self._shop_store.record_escalation(arguments.order_id, arguments.reason)
        return {"escalated": True, "ticket_id": str(ticket_id), "already_open": not is_new}


class AgentToolbox:
    # The tools the model may call; a new tool is one new class in this list.
    def __init__(self, tools: list[AgentTool]) -> None:
        self._tools = {tool.name: tool for tool in tools}

    def tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.arguments_model.model_json_schema(),
                },
            }
            for tool in self._tools.values()
        ]

    async def call(self, tool_name: str, raw_arguments: str) -> ToolResult:
        # Mistakes go back to the model as errors it can correct, never as crashes.
        tool = self._tools.get(tool_name)
        if tool is None:
            return {"error": f"unknown tool {tool_name}"}
        try:
            arguments = tool.arguments_model.model_validate_json(raw_arguments or "{}")
        except ValidationError as error:
            return {"error": f"bad arguments: {error.errors()[0]['msg']}"}
        return await tool.run(arguments)


def shop_toolbox(shop_store: ShopStore) -> AgentToolbox:
    return AgentToolbox(
        [
            LookupOrder(shop_store),
            ListCustomerOrders(shop_store),
            CheckRefundEligibility(shop_store),
            IssueRefund(shop_store),
            EscalateToHuman(shop_store),
        ]
    )
