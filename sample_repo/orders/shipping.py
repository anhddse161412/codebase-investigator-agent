from decimal import Decimal

from orders.money import ZERO, money

SHIPPING_RATES = {
    "hanoi": Decimal("4.50"),
    "hcmc": Decimal("5.50"),
    "other": Decimal("8.00"),
    "pickup": Decimal("0.00"),
}
FREE_SHIPPING_THRESHOLD = Decimal("75.00")
EXPRESS_SURCHARGE = Decimal("6.00")


def shipping_fee(region: str, express: bool, discounted_merchandise: Decimal) -> Decimal:
    """Return the shipping fee for an order's region and delivery speed."""
    if region not in SHIPPING_RATES:
        raise ValueError(f"Unknown shipping region: {region!r}")
    if discounted_merchandise < ZERO:
        raise ValueError("Discounted merchandise total cannot be negative")

    fee = SHIPPING_RATES[region]
    if discounted_merchandise >= FREE_SHIPPING_THRESHOLD:
        return ZERO
    if express and region != "pickup":
        fee += EXPRESS_SURCHARGE
    return money(fee)
