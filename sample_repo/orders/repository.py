from orders.models import Order


class OrderNotFound(LookupError):
    def __init__(self, order_id: str) -> None:
        self.order_id = order_id
        super().__init__(f"Order not found: {order_id}")


class InMemoryOrderRepository:
    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}

    def save(self, order: Order) -> None:
        self._orders[order.order_id] = order

    def get(self, order_id: str) -> Order:
        try:
            return self._orders[order_id]
        except KeyError as exc:
            raise OrderNotFound(order_id) from exc

    def delete(self, order_id: str) -> None:
        self._orders.pop(order_id, None)

    def all(self) -> list[Order]:
        return list(self._orders.values())

    def list_by_customer(self, customer_id: str) -> list[Order]:
        return [
            order
            for order in self._orders.values()
            if order.customer.name == customer_id
        ]
