from dataclasses import dataclass
from decimal import Decimal

from orders.discounts import calculate_discount
from orders.models import Order
from orders.money import ZERO, money
from orders.shipping import shipping_fee
from orders.tax import calculate_tax


@dataclass(frozen=True)
class PriceBreakdown:
    subtotal: Decimal
    discount: Decimal
    discounted_subtotal: Decimal
    shipping: Decimal
    tax: Decimal
    total: Decimal


def calculate_total(order: Order) -> PriceBreakdown:
    subtotal = money(sum((item.subtotal() for item in order.items), ZERO))
    discount = calculate_discount(order, subtotal)
    discounted_subtotal = money(subtotal - discount)
    shipping = shipping_fee(order.shipping_region, order.express, discounted_subtotal)
    tax = calculate_tax(order.shipping_region, subtotal)
    total = money(discounted_subtotal + shipping + tax)
    return PriceBreakdown(
        subtotal=subtotal,
        discount=discount,
        discounted_subtotal=discounted_subtotal,
        shipping=shipping,
        tax=tax,
        total=total,
    )
