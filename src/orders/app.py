"""HTTP interface of the orders service."""

import os
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
from fastapi import APIRouter, Depends, FastAPI, Response
from prometheus_client import Counter

from orders.domain import Order, OrderRequest, OrderStatus, OrderStore, new_order
from orders.payments_client import PaymentOutcomeUnknown, PaymentsClient, PaymentStatus
from orders.runtime import RuntimeSettings, ServiceError, create_base_app, fault_gate

SERVICE = "orders"
_STATUS = {
    PaymentStatus.AUTHORISED: OrderStatus.CONFIRMED,
    PaymentStatus.DECLINED: OrderStatus.PAYMENT_DECLINED,
}


@dataclass(frozen=True)
class PaymentsSettings:
    base_url: str = "http://localhost:8081"
    timeout_seconds: float = 2.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "PaymentsSettings":
        timeout = float(env.get("PAYMENTS_TIMEOUT_SECONDS", "2"))
        if not 0 < timeout <= 30:
            raise ValueError("PAYMENTS_TIMEOUT_SECONDS must be above 0 and at most 30")
        return cls(env.get("PAYMENTS_URL", "http://localhost:8081"), timeout)


def create_app(
    settings: RuntimeSettings | None = None,
    payments: PaymentsSettings | None = None,
    *,
    store: OrderStore | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or RuntimeSettings.from_env(SERVICE)
    payments = payments or PaymentsSettings.from_env()
    orders = store or OrderStore()
    http = httpx2.AsyncClient(
        base_url=payments.base_url,
        timeout=payments.timeout_seconds,
        transport=transport,
        trust_env=False,
    )
    client = PaymentsClient(http, timeout_seconds=payments.timeout_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with http:
            yield

    app = create_base_app(settings, title="OP.see demo: orders", lifespan=lifespan)
    outcomes = Counter(
        "orders_payment_outcomes_total",
        "Results of asking for payment",
        ["outcome"],
        registry=app.state.registry,
    )
    router = APIRouter(tags=["orders"], dependencies=[Depends(fault_gate(settings))])

    async def settle(order: Order) -> Order:
        """Ask for payment and record the result, or fail clearly and keep the order."""
        try:
            reply = await client.pay(order)
        except PaymentOutcomeUnknown as unknown:
            outcomes.labels("unknown").inc()
            fields = {"order_id": order.id, "reason": unknown.reason}
            app.state.logger.warning("payment.unknown", extra={"fields": fields})
            raise ServiceError(
                503,
                "payment_unknown",
                "The payment service gave no clear answer. The order is saved; "
                "retry its payment, do not create a new order",
                extra={"order_id": str(order.id), "retry": f"/orders/{order.id}/payment"},
                retry_after=5,
            ) from None
        outcomes.labels(reply.status.value).inc()
        settled = order.model_copy(update={"status": _STATUS[reply.status], "payment_id": reply.id})
        orders.save(settled)
        return settled

    def find(order_id: uuid.UUID) -> Order:
        if order := orders.get(order_id):
            return order
        raise ServiceError(404, "not_found", "No such order")

    @router.post("/orders", status_code=201)
    async def create_order(body: OrderRequest, response: Response) -> Order:
        order = new_order(body)
        orders.save(order)  # before paying, so a payment can never exist without its order
        response.headers["Location"] = f"/orders/{order.id}"
        return await settle(order)

    @router.get("/orders/{order_id}")
    async def read_order(order_id: uuid.UUID) -> Order:
        return find(order_id)

    @router.post("/orders/{order_id}/payment")
    async def retry_payment(order_id: uuid.UUID) -> Order:
        """Finish an order whose payment result is unknown. Settled orders are returned as is."""
        order = find(order_id)
        return await settle(order) if order.status is OrderStatus.PAYMENT_UNKNOWN else order

    app.include_router(router)
    return app
