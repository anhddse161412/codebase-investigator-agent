import pytest

from orders.validators import OrderValidationError, validate_order


def test_valid_order_passes(make_order) -> None:
    validate_order(make_order())


def test_invalid_order_reports_all_problems(make_order, make_item) -> None:
    order = make_order(
        make_item(unit_price="-1.00", quantity=0, category="gift"),
        customer_id=" ",
        tier="gold",
        region="danang",
    )
    order.order_id = ""

    with pytest.raises(OrderValidationError) as exc_info:
        validate_order(order)

    errors = exc_info.value.errors
    assert len(errors) == 7
    assert any("order_id" in error for error in errors)
    assert any("customer_id" in error for error in errors)
    assert any("customer tier" in error for error in errors)
    assert any("category" in error for error in errors)
    assert any("unit_price" in error for error in errors)
    assert any("quantity" in error for error in errors)
    assert any("shipping region" in error for error in errors)


def test_empty_order_is_rejected(make_order) -> None:
    order = make_order()
    order.items = []

    with pytest.raises(OrderValidationError, match="at least one item"):
        validate_order(order)
