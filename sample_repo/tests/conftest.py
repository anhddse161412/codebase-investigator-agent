from collections.abc import Callable
from decimal import Decimal

import pytest

from orders.models import Customer, Order, OrderItem


@pytest.fixture
def make_item() -> Callable[..., OrderItem]:
    def _make_item(
        sku: str = "BOOK-001",
        unit_price: str = "20.00",
        quantity: int = 1,
        category: str = "book",
        title: str = "Clean Code",
    ) -> OrderItem:
        return OrderItem(
            sku=sku,
            title=title,
            unit_price=Decimal(unit_price),
            quantity=quantity,
            category=category,
        )

    return _make_item


@pytest.fixture
def make_order(make_item: Callable[..., OrderItem]) -> Callable[..., Order]:
    def _make_order(
        *items: OrderItem,
        customer_id: str = "C-100",
        customer_name: str = "An Nguyen",
        tier: str = "standard",
        order_id: str = "ORD-1001",
        coupon_code: str | None = None,
        region: str = "hanoi",
        express: bool = False,
    ) -> Order:
        order_items = list(items) if items else [make_item()]
        return Order(
            order_id=order_id,
            customer=Customer(customer_id=customer_id, name=customer_name, tier=tier),
            items=order_items,
            coupon_code=coupon_code,
            shipping_region=region,
            express=express,
        )

    return _make_order
