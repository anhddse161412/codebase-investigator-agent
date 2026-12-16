from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class OrderStatus(str, Enum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    tier: str = "standard"


@dataclass(frozen=True)
class OrderItem:
    sku: str
    title: str
    unit_price: Decimal
    quantity: int
    category: str = "book"

    def subtotal(self) -> Decimal:
        return self.unit_price * self.quantity


@dataclass
class Order:
    order_id: str
    customer: Customer
    items: list[OrderItem]
    status: OrderStatus = OrderStatus.DRAFT
    coupon_code: str | None = None
    shipping_region: str = "hanoi"
    express: bool = False
