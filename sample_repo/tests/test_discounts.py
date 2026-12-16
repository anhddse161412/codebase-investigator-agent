from decimal import Decimal

from orders.discounts import calculate_discount, discountable_subtotal


def test_discountable_subtotal_excludes_digital_items(make_order, make_item) -> None:
    order = make_order(
        make_item(sku="B-1", unit_price="30.00"),
        make_item(sku="S-1", unit_price="20.00", category="stationery"),
        make_item(sku="D-1", unit_price="40.00", category="digital"),
    )

    assert discountable_subtotal(order) == Decimal("50.00")


def test_vip_discount_excludes_digital_items(make_order, make_item) -> None:
    order = make_order(
        make_item(sku="B-1", unit_price="50.00"),
        make_item(sku="D-1", unit_price="30.00", category="digital"),
        tier="vip",
    )

    assert calculate_discount(order, Decimal("80.00")) == Decimal("5.00")


def test_welcome10_discount_excludes_digital_items(make_order, make_item) -> None:
    order = make_order(
        make_item(sku="B-1", unit_price="30.00"),
        make_item(sku="D-1", unit_price="70.00", category="digital"),
        coupon_code="WELCOME10",
    )

    assert calculate_discount(order, Decimal("100.00")) == Decimal("3.00")


def test_welcome10_is_capped_at_25(make_order, make_item) -> None:
    order = make_order(
        make_item(sku="B-1", unit_price="400.00"),
        coupon_code="WELCOME10",
    )

    assert calculate_discount(order, Decimal("400.00")) == Decimal("25.00")


def test_plus_tier_requires_minimum_subtotal(make_order, make_item) -> None:
    below = make_order(make_item(unit_price="39.99"), tier="plus")
    at_threshold = make_order(
        make_item(unit_price="40.00"),
        tier="plus",
        order_id="ORD-1002",
    )

    assert calculate_discount(below, Decimal("39.99")) == Decimal("0.00")
    assert calculate_discount(at_threshold, Decimal("40.00")) == Decimal("2.00")


def test_books5_is_fixed_and_requires_fifty(make_order, make_item) -> None:
    below = make_order(make_item(unit_price="49.99"), coupon_code="BOOKS5")
    at_threshold = make_order(
        make_item(unit_price="50.00"),
        coupon_code="BOOKS5",
        order_id="ORD-1002",
    )

    assert calculate_discount(below, Decimal("49.99")) == Decimal("0.00")
    assert calculate_discount(at_threshold, Decimal("50.00")) == Decimal("5.00")


def test_larger_discount_wins_and_discounts_do_not_stack(make_order, make_item) -> None:
    order = make_order(
        make_item(unit_price="100.00"),
        tier="vip",
        coupon_code="BOOKS5",
    )

    assert calculate_discount(order, Decimal("100.00")) == Decimal("10.00")


def test_unknown_coupon_is_ignored(make_order, make_item) -> None:
    order = make_order(
        make_item(unit_price="20.00"),
        coupon_code="NOT-A-COUPON",
    )

    assert calculate_discount(order, Decimal("20.00")) == Decimal("0.00")
