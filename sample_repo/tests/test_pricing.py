from decimal import Decimal

from orders.pricing import PriceBreakdown, calculate_total


def test_total_without_discount(make_order, make_item) -> None:
    order = make_order(make_item(unit_price="40.00"))

    assert calculate_total(order) == PriceBreakdown(
        subtotal=Decimal("40.00"),
        discount=Decimal("0.00"),
        discounted_subtotal=Decimal("40.00"),
        shipping=Decimal("4.50"),
        tax=Decimal("3.20"),
        total=Decimal("47.70"),
    )


def test_total_taxes_discounted_merchandise(make_order, make_item) -> None:
    order = make_order(make_item(unit_price="100.00"), tier="vip")

    breakdown = calculate_total(order)

    assert breakdown.discount == Decimal("10.00")
    assert breakdown.discounted_subtotal == Decimal("90.00")
    assert breakdown.shipping == Decimal("0.00")
    assert breakdown.tax == Decimal("7.20")
    assert breakdown.total == Decimal("97.20")


def test_express_order_above_threshold_pays_express_fee(make_order, make_item) -> None:
    order = make_order(make_item(unit_price="80.00"), express=True)

    breakdown = calculate_total(order)

    assert breakdown.shipping == Decimal("6.00")
    assert breakdown.tax == Decimal("6.40")
    assert breakdown.total == Decimal("92.40")


def test_pickup_order_has_no_shipping_or_tax(make_order, make_item) -> None:
    order = make_order(make_item(unit_price="20.00"), region="pickup", express=True)

    breakdown = calculate_total(order)

    assert breakdown.shipping == Decimal("0.00")
    assert breakdown.tax == Decimal("0.00")
    assert breakdown.total == Decimal("20.00")
