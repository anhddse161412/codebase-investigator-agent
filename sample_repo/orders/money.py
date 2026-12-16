from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    """Round a monetary amount to cents using commercial rounding."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)
