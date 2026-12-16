from decimal import Decimal

import pytest

from orders.tax import calculate_tax, tax_rate


@pytest.mark.parametrize(
    ("region", "expected"),
    [
        ("hanoi", "0.08"),
        ("hcmc", "0.08"),
        ("other", "0.10"),
        ("pickup", "0.00"),
    ],
)
def test_tax_rates(region: str, expected: str) -> None:
    assert tax_rate(region) == Decimal(expected)


def test_tax_uses_commercial_rounding() -> None:
    assert calculate_tax("other", Decimal("19.95")) == Decimal("2.00")


def test_pickup_has_zero_tax() -> None:
    assert calculate_tax("pickup", Decimal("100.00")) == Decimal("0.00")


def test_unknown_region_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown shipping region"):
        calculate_tax("danang", Decimal("10.00"))
