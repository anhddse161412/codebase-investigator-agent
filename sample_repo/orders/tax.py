from decimal import Decimal

from orders.money import ZERO, money

TAX_RATES = {
    "hanoi": Decimal("0.08"),
    "hcmc": Decimal("0.08"),
    "other": Decimal("0.10"),
    "pickup": Decimal("0.00"),
}


def tax_rate(region: str) -> Decimal:
    if region not in TAX_RATES:
        raise ValueError(f"Unknown shipping region: {region!r}")
    return TAX_RATES[region]


def calculate_tax(region: str, taxable_merchandise: Decimal) -> Decimal:
    """Return tax on the discounted merchandise subtotal (shipping is not taxed)."""
    if taxable_merchandise < ZERO:
        raise ValueError("Taxable merchandise total cannot be negative")
    return money(taxable_merchandise * tax_rate(region))
