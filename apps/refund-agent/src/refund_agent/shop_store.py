import uuid
from dataclasses import dataclass
from typing import Any

import asyncpg

from refund_agent.refund_policy import OrderFacts

FIND_ORDER = """
SELECT o.id, o.status, o.total_paise, o.ordered_days_ago, o.delivered_days_ago, o.delivery_delay_days,
       c.name AS customer_name, c.phone, c.email,
       (SELECT json_agg(json_build_object('name', i.name, 'quantity', i.quantity, 'price_paise', i.price_paise))
        FROM shop_order_items i WHERE i.order_id = o.id) AS items,
       EXISTS (SELECT 1 FROM shop_refunds r WHERE r.order_id = o.id) AS already_refunded
FROM shop_orders o JOIN shop_customers c ON c.id = o.customer_id WHERE o.id = $1
"""
CUSTOMER_ORDERS = """
SELECT o.id, o.status, o.total_paise, o.delivered_days_ago,
       (SELECT string_agg(i.name, ', ') FROM shop_order_items i WHERE i.order_id = o.id) AS items
FROM shop_orders o JOIN shop_customers c ON c.id = o.customer_id
WHERE c.phone = $1 ORDER BY o.ordered_days_ago LIMIT 20
"""
# ON CONFLICT on the order id makes a repeated refund a no-op instead of a second payment.
INSERT_REFUND = """
INSERT INTO shop_refunds (order_id, amount_paise, reason) VALUES ($1, $2, $3)
ON CONFLICT (order_id) DO NOTHING RETURNING id
"""
# A repeat hand-over returns the order's existing ticket; xmax = 0 only on a freshly inserted row.
INSERT_ESCALATION = """
INSERT INTO shop_escalations (order_id, reason) VALUES ($1, $2)
ON CONFLICT (order_id) DO UPDATE SET order_id = EXCLUDED.order_id
RETURNING id, (xmax = 0) AS created
"""
# Migration 0008 seeds this order as already refunded; a reset keeps it so that demo case still works.
SEEDED_REFUND_ORDER_ID = "1045"
CLEAR_AGENT_REFUNDS = "DELETE FROM shop_refunds WHERE order_id <> $1"
CLEAR_TICKETS = "DELETE FROM shop_escalations"


@dataclass(frozen=True, slots=True)
class ShopReset:
    refunds_cleared: int
    tickets_cleared: int


def deleted_rows(command_status: str) -> int:
    # asyncpg returns the command tag, e.g. "DELETE 3".
    return int(command_status.rsplit(" ", 1)[1])


@dataclass(frozen=True, slots=True)
class OrderRecord:
    facts: OrderFacts
    details: dict[str, Any]


def rupees(paise: int) -> float:
    return paise / 100


class ShopStore:
    def __init__(self, postgres_pool: asyncpg.Pool) -> None:
        self._postgres_pool = postgres_pool

    async def find_order(self, order_id: str) -> OrderRecord | None:
        order_row = await self._postgres_pool.fetchrow(FIND_ORDER, order_id)
        if order_row is None:
            return None
        facts = OrderFacts(
            order_id=order_row["id"],
            status=order_row["status"],
            total_paise=order_row["total_paise"],
            delivered_days_ago=order_row["delivered_days_ago"],
            delivery_delay_days=order_row["delivery_delay_days"],
            already_refunded=order_row["already_refunded"],
        )
        details = {
            "order_id": order_row["id"],
            "status": order_row["status"],
            "total_inr": rupees(order_row["total_paise"]),
            "ordered_days_ago": order_row["ordered_days_ago"],
            "delivered_days_ago": order_row["delivered_days_ago"],
            "delivery_delay_days": order_row["delivery_delay_days"],
            "already_refunded": order_row["already_refunded"],
            "customer": {"name": order_row["customer_name"], "phone": order_row["phone"], "email": order_row["email"]},
            "items": order_row["items"],
        }
        return OrderRecord(facts=facts, details=details)

    async def customer_orders(self, phone_digits: str) -> list[dict[str, Any]]:
        order_rows = await self._postgres_pool.fetch(CUSTOMER_ORDERS, phone_digits)
        return [
            {
                "order_id": order_row["id"],
                "status": order_row["status"],
                "total_inr": rupees(order_row["total_paise"]),
                "delivered_days_ago": order_row["delivered_days_ago"],
                "items": order_row["items"],
            }
            for order_row in order_rows
        ]

    async def record_refund(self, order_id: str, amount_paise: int, reason: str) -> uuid.UUID | None:
        # None means this order was refunded before.
        refund_id: uuid.UUID | None = await self._postgres_pool.fetchval(INSERT_REFUND, order_id, amount_paise, reason)
        return refund_id

    async def record_escalation(self, order_id: str, reason: str) -> tuple[uuid.UUID, bool]:
        # Returns the ticket id and whether it is new.
        ticket_row = await self._postgres_pool.fetchrow(INSERT_ESCALATION, order_id, reason)
        if ticket_row is None:
            raise RuntimeError("ticket insert returned no row")
        return ticket_row["id"], ticket_row["created"]

    async def reset_demo(self) -> ShopReset:
        async with self._postgres_pool.acquire() as connection, connection.transaction():
            refunds_status = await connection.execute(CLEAR_AGENT_REFUNDS, SEEDED_REFUND_ORDER_ID)
            tickets_status = await connection.execute(CLEAR_TICKETS)
        return ShopReset(deleted_rows(refunds_status), deleted_rows(tickets_status))
