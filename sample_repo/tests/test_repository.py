import pytest

from orders.repository import InMemoryOrderRepository, OrderNotFound


def test_save_and_get_roundtrip(make_order) -> None:
    repository = InMemoryOrderRepository()
    order = make_order()

    repository.save(order)

    assert repository.get("ORD-1001") is order


def test_get_missing_order_raises_not_found() -> None:
    repository = InMemoryOrderRepository()

    with pytest.raises(OrderNotFound):
        repository.get("missing")


def test_save_overwrites_existing_order(make_order) -> None:
    repository = InMemoryOrderRepository()
    repository.save(make_order(order_id="ORD-1", customer_id="C-1"))
    replacement = make_order(order_id="ORD-1", customer_id="C-2")

    repository.save(replacement)

    assert repository.get("ORD-1") is replacement


def test_list_by_customer_matches_id_not_name(make_order) -> None:
    repository = InMemoryOrderRepository()
    first = make_order(order_id="ORD-1", customer_id="C-100", customer_name="An Nguyen")
    second = make_order(order_id="ORD-2", customer_id="C-200", customer_name="Binh Tran")
    repository.save(first)
    repository.save(second)

    assert repository.list_by_customer("C-100") == [first]


def test_list_by_customer_returns_empty_for_unknown_id(make_order) -> None:
    repository = InMemoryOrderRepository()
    repository.save(make_order(order_id="ORD-1", customer_id="C-100"))

    assert repository.list_by_customer("C-999") == []
