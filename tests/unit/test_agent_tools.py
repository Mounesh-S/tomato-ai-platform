from typing import Any

import pytest

from refund_agent.agent_tools import ListCustomerOrders, PhoneArguments


class FakeShopStore:
    def __init__(self) -> None:
        self.phones: list[str] = []

    async def customer_orders(self, phone: str) -> list[dict[str, Any]]:
        self.phones.append(phone)
        return [{"order_id": "1047"}]


@pytest.mark.parametrize(
    "written", ["9876543210", "+91 98765 43210", "98765-43210", "98765 43210 is a phone", "phone: 98765 43210"]
)
async def test_the_number_is_found_however_it_is_written(written: str) -> None:
    shop_store = FakeShopStore()
    result = await ListCustomerOrders(shop_store).run(PhoneArguments(phone=written))  # type: ignore[arg-type]
    assert shop_store.phones == ["9876543210"]
    assert result == {"orders": [{"order_id": "1047"}]}


async def test_text_without_a_number_asks_for_it() -> None:
    shop_store = FakeShopStore()
    result = await ListCustomerOrders(shop_store).run(PhoneArguments(phone="I do not remember it"))  # type: ignore[arg-type]
    assert shop_store.phones == []
    assert "error" in result
