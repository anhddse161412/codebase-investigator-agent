from decimal import Decimal

import pytest

from orders.models import OrderStatus
from orders.repository import InMemoryOrderRepository, OrderNotFound
from orders.service import InvalidOrderTransition, OrderService
from orders.validators import OrderValidationError


def test_place_order_confirms_and_persists(make_order, make_item) -> None:
    repository = InMemoryOrderRepository()
    service = OrderService(repository)
    order = make_order(make_item(unit_price="40.00"))

    breakdown = service.place_order(order)

    assert order.status is OrderStatus.CONFIRMED
    assert repository.get("ORD-1001") is order
    assert breakdown.total == Decimal("47.70")


def test_place_order_rejects_invalid_order(make_order) -> None:
    repository = InMemoryOrderRepository()
    service = OrderService(repository)
    order = make_order()
    order.items = []

    with pytest.raises(OrderValidationError):
        service.place_order(order)

    assert repository.all() == []
    assert order.status is OrderStatus.DRAFT


def test_ship_confirmed_order(make_order) -> None:
    service = OrderService()
    order = make_order()
    service.place_order(order)

    shipped = service.ship_order("ORD-1001")

    assert shipped is order
    assert order.status is OrderStatus.SHIPPED


def test_ship_requires_confirmed_status(make_order) -> None:
    service = OrderService()
    order = make_order()
    service.repository.save(order)

    with pytest.raises(InvalidOrderTransition):
        service.ship_order("ORD-1001")


def test_cancel_confirmed_order(make_order) -> None:
    service = OrderService()
    order = make_order()
    service.place_order(order)

    cancelled = service.cancel_order("ORD-1001")

    assert cancelled is order
    assert order.status is OrderStatus.CANCELLED


def test_cannot_cancel_shipped_order(make_order) -> None:
    service = OrderService()
    order = make_order()
    service.place_order(order)
    service.ship_order("ORD-1001")

    with pytest.raises(InvalidOrderTransition):
        service.cancel_order("ORD-1001")

    assert order.status is OrderStatus.SHIPPED


def test_cannot_cancel_twice(make_order) -> None:
    service = OrderService()
    order = make_order()
    service.place_order(order)
    service.cancel_order("ORD-1001")

    with pytest.raises(InvalidOrderTransition):
        service.cancel_order("ORD-1001")


def test_missing_order_raises_not_found() -> None:
    service = OrderService()

    with pytest.raises(OrderNotFound):
        service.get_order("missing")
