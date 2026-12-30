"""Client for the payments service."""

import asyncio
import uuid
from enum import StrEnum

import httpx2
from pydantic import BaseModel, ValidationError

from orders.domain import Order
from orders.runtime import CORRELATION_HEADER, correlation_id


class PaymentStatus(StrEnum):
    AUTHORISED = "authorised"
    DECLINED = "declined"


class PaymentReply(BaseModel):
    """The fields orders relies on. Extra fields are ignored so payments can add new ones."""

    id: uuid.UUID
    order_id: uuid.UUID
    amount_minor: int
    currency: str
    status: PaymentStatus


class PaymentOutcomeUnknown(Exception):
    """No clear answer. The payment may have happened, so it must not be treated as failed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PaymentsClient:
    def __init__(self, http: httpx2.AsyncClient, *, timeout_seconds: float) -> None:
        self._http, self._timeout = http, timeout_seconds

    async def pay(self, order: Order) -> PaymentReply:
        """Ask for payment once. The order ID is the idempotency key, so asking again is safe."""
        try:
            # httpx2 limits each network step; this limits the whole call.
            async with asyncio.timeout(self._timeout):
                response = await self._http.post(
                    "/payments",
                    json={
                        "order_id": str(order.id),
                        "amount_minor": order.total_minor,
                        "currency": order.currency.value,
                    },
                    headers={
                        "Idempotency-Key": str(order.id),
                        CORRELATION_HEADER: correlation_id.get(),
                    },
                )
        except (TimeoutError, httpx2.TimeoutException):
            raise PaymentOutcomeUnknown("timeout") from None
        except httpx2.HTTPError as error:
            raise PaymentOutcomeUnknown("unreachable") from error

        if response.status_code not in (200, 201):
            raise PaymentOutcomeUnknown(f"status_{response.status_code}")
        try:
            reply = PaymentReply.model_validate_json(response.content)
        except ValidationError:
            raise PaymentOutcomeUnknown("invalid_reply") from None
        expected = (order.id, order.total_minor, order.currency.value)
        if (reply.order_id, reply.amount_minor, reply.currency) != expected:
            raise PaymentOutcomeUnknown("mismatched_reply")
        return reply
