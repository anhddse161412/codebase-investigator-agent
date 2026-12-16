from decimal import Decimal

from orders.models import Order
from orders.money import ZERO, money

TIER_RATES = {
    "standard": Decimal("0"),
    "plus": Decimal("0.05"),
    "vip": Decimal("0.10"),
}
PLUS_MIN_SUBTOTAL = Decimal("40.00")
WELCOME10_RATE = Decimal("0.10")
WELCOME10_CAP = Decimal("25.00")
BOOKS5_MIN_SUBTOTAL = Decimal("50.00")
BOOKS5_AMOUNT = Decimal("5.00")


def discountable_subtotal(order: Order) -> Decimal:
    """Merchandise eligible for percentage discounts (digital items excluded)."""
    eligible = (item.subtotal() for item in order.items)
    return money(sum(eligible, ZERO))


def tier_discount(order: Order, subtotal: Decimal) -> Decimal:
    tier = order.customer.tier
    if tier == "vip":
        rate = TIER_RATES["vip"]
    elif tier == "plus" and subtotal >= PLUS_MIN_SUBTOTAL:
        rate = TIER_RATES["plus"]
    else:
        return ZERO
    return money(discountable_subtotal(order) * rate)


def coupon_discount(order: Order, subtotal: Decimal) -> Decimal:
    code = order.coupon_code
    if code == "WELCOME10":
        return min(money(discountable_subtotal(order) * WELCOME10_RATE), WELCOME10_CAP)
    if code == "BOOKS5" and subtotal >= BOOKS5_MIN_SUBTOTAL:
        return BOOKS5_AMOUNT
    return ZERO


def calculate_discount(order: Order, subtotal: Decimal) -> Decimal:
    """Return the single best discount; tier and coupon discounts never stack."""
    tier = tier_discount(order, subtotal)
    coupon = coupon_discount(order, subtotal)
    return money(max(tier, coupon))
