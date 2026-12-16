from decimal import Decimal

import pytest

from orders.shipping import shipping_fee


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("hanoi", "4.50"),
        ("hcmc", "5.50"),
        ("other", "8.00"),
        ("pickup", "0.00"),
    ],
)
def test_standard_shipping_rates(region: str, expected: str) -> None:
    assert shipping_fee(region, False, Decimal("20.00")) == Decimal(expected)


def test_base_fee_is_waived_at_threshold() -> None:
    assert shipping_fee("hanoi", False, Decimal("74.99")) == Decimal("4.50")
    assert shipping_fee("hanoi", False, Decimal("75.00")) == Decimal("0.00")


def test_express_below_threshold_adds_surcharge() -> None:
    assert shipping_fee("hcmc", True, Decimal("20.00")) == Decimal("11.50")


def test_express_above_threshold_still_pays_express_surcharge() -> None:
    assert shipping_fee("hanoi", True, Decimal("80.00")) == Decimal("6.00")


def test_express_is_not_charged_for_pickup() -> None:
    assert shipping_fee("pickup", True, Decimal("20.00")) == Decimal("0.00")


def test_unknown_region_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown shipping region"):
        shipping_fee("danang", False, Decimal("20.00"))
