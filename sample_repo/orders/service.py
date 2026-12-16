from orders.models import Order, OrderStatus
from orders.pricing import PriceBreakdown, calculate_total
from orders.repository import InMemoryOrderRepository
from orders.validators import validate_order


class InvalidOrderTransition(ValueError):
    pass


class OrderService:
    def __init__(self, repository: InMemoryOrderRepository | None = None) -> None:
        self.repository = repository or InMemoryOrderRepository()

    def place_order(self, order: Order) -> PriceBreakdown:
        validate_order(order)
        if order.status != OrderStatus.DRAFT:
            raise InvalidOrderTransition(f"cannot place order in status {order.status.value!r}")
        breakdown = calculate_total(order)
        order.status = OrderStatus.CONFIRMED
        self.repository.save(order)
        return breakdown

    def get_order(self, order_id: str) -> Order:
        return self.repository.get(order_id)

    def get_total(self, order_id: str) -> PriceBreakdown:
        return calculate_total(self.repository.get(order_id))

    def ship_order(self, order_id: str) -> Order:
        order = self.repository.get(order_id)
        if order.status != OrderStatus.CONFIRMED:
            raise InvalidOrderTransition(f"cannot ship order in status {order.status.value!r}")
        order.status = OrderStatus.SHIPPED
        self.repository.save(order)
        return order

    def cancel_order(self, order_id: str) -> Order:
        order = self.repository.get(order_id)
        if order.status == OrderStatus.CANCELLED:
            return order
        order.status = OrderStatus.CANCELLED
        self.repository.save(order)
        return order
