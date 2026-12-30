"""Order rules and storage. No HTTP here."""

import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class Currency(StrEnum):
    INR = "INR"
    USD = "USD"
    EUR = "EUR"


class OrderStatus(StrEnum):
    CONFIRMED = "confirmed"
    PAYMENT_DECLINED = "payment_declined"
    # The payment service did not answer clearly. It may or may not have taken the payment.
    PAYMENT_UNKNOWN = "payment_unknown"


class OrderLine(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sku: Annotated[str, Field(pattern=r"^[A-Z0-9-]{3,32}$")]
    quantity: Annotated[int, Field(strict=True, ge=1, le=100)]
    unit_price_minor: Annotated[int, Field(strict=True, ge=1, le=10_000)]


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # The required prefix keeps real customer details out of the demo.
    customer_ref: Annotated[str, Field(pattern=r"^SYNTHETIC-[A-Z0-9-]{1,40}$")]
    currency: Currency
    lines: Annotated[tuple[OrderLine, ...], Field(min_length=1, max_length=50)]

    @property
    def total_minor(self) -> int:
        return sum(line.quantity * line.unit_price_minor for line in self.lines)


class Order(BaseModel):
    id: uuid.UUID
    customer_ref: str
    currency: Currency
    lines: tuple[OrderLine, ...]
    total_minor: int
    status: OrderStatus
    payment_id: uuid.UUID | None
    created_at: datetime


def new_order(request: OrderRequest) -> Order:
    return Order(
        id=uuid.uuid4(),
        customer_ref=request.customer_ref,
        currency=request.currency,
        lines=request.lines,
        total_minor=request.total_minor,
        status=OrderStatus.PAYMENT_UNKNOWN,  # until the payment service answers
        payment_id=None,
        created_at=datetime.now(UTC),
    )


class OrderStore:
    """In-memory storage: lost on restart and not shared between replicas. Bounded in size."""

    def __init__(self, capacity: int = 10_000) -> None:
        self._capacity = capacity
        self._orders: OrderedDict[uuid.UUID, Order] = OrderedDict()

    def save(self, order: Order) -> None:
        if order.id not in self._orders and len(self._orders) >= self._capacity:
            self._orders.popitem(last=False)
        self._orders[order.id] = order

    def get(self, order_id: uuid.UUID) -> Order | None:
        return self._orders.get(order_id)
