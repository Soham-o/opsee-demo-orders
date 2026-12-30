import asyncio
import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from generate_orders import generate

from orders.app import PaymentsSettings, create_app
from orders.domain import OrderRequest, OrderStore, new_order
from orders.runtime import RuntimeSettings

Handler = Callable[[httpx2.Request], Any]
ORDER = {
    "customer_ref": "SYNTHETIC-CUSTOMER-0001",
    "currency": "INR",
    "lines": [
        {"sku": "DEMO-MUG", "quantity": 2, "unit_price_minor": 499},
        {"sku": "DEMO-LAMP", "quantity": 1, "unit_price_minor": 2499},
    ],
}
TOTAL = 2 * 499 + 2499


def reply(request: httpx2.Request, code: int = 201, **changes: Any) -> httpx2.Response:
    sent = json.loads(request.content)
    result = {"id": str(uuid.uuid4()), "status": "authorised", "new_field": 1, **sent, **changes}
    return httpx2.Response(code, json=result)


def client(handler: Handler, timeout: float = 1) -> TestClient:
    return TestClient(
        create_app(
            RuntimeSettings("orders"),
            PaymentsSettings("http://payments.test", timeout),
            transport=httpx2.MockTransport(handler),
        )
    )


def test_order_is_confirmed_and_payment_is_asked_correctly() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return reply(request)

    c = client(handler)
    created = c.post("/orders", json=ORDER, headers={"X-Correlation-ID": "trace-9"})
    order = created.json()
    assert created.status_code == 201
    assert (order["status"], order["total_minor"]) == ("confirmed", TOTAL)
    assert created.headers["Location"] == f"/orders/{order['id']}"
    assert c.get(f"/orders/{order['id']}").json() == order

    (sent,) = seen
    assert sent.url.path == "/payments"
    assert json.loads(sent.content)["amount_minor"] == TOTAL
    assert sent.headers["Idempotency-Key"] == order["id"]
    assert sent.headers["X-Correlation-ID"] == "trace-9"


def test_declined_payment_is_a_clear_result_not_an_error() -> None:
    created = client(lambda r: reply(r, status="declined")).post("/orders", json=ORDER)
    assert created.status_code == 201
    assert created.json()["status"] == "payment_declined"


def unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


def read_timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (unreachable, "unreachable"),
        (read_timeout, "timeout"),
        (lambda _: httpx2.Response(500), "status_500"),
        (lambda _: httpx2.Response(422), "status_422"),
        (lambda _: httpx2.Response(201, text="<html>"), "invalid_reply"),
        (lambda r: reply(r, status="maybe"), "invalid_reply"),
        (lambda r: reply(r, amount_minor=1), "mismatched_reply"),
        (lambda r: reply(r, order_id=str(uuid.uuid4())), "mismatched_reply"),
    ],
)
def test_unclear_payment_is_never_reported_as_success_or_failure(
    handler: Handler, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    c = client(handler)
    failed = c.post("/orders", json=ORDER)
    assert failed.status_code == 503
    assert failed.headers["Retry-After"] == "5"
    assert failed.json()["code"] == "payment_unknown"
    assert f'"reason": "{reason}"' in capsys.readouterr().out
    saved = c.get(f"/orders/{failed.json()['order_id']}").json()
    assert (saved["status"], saved["payment_id"]) == ("payment_unknown", None)
    assert 'orders_payment_outcomes_total{outcome="unknown"} 1.0' in c.get("/metrics").text


def test_whole_call_is_limited_even_if_each_step_is_fast() -> None:
    async def hang(_: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        raise AssertionError("not reached")

    started = time.monotonic()
    assert client(hang, timeout=0.05).post("/orders", json=ORDER).status_code == 503
    assert time.monotonic() - started < 5


def test_retry_settles_the_same_order_with_the_same_key() -> None:
    keys: list[str] = []

    def lost_then_found(request: httpx2.Request) -> httpx2.Response:
        keys.append(request.headers["Idempotency-Key"])
        if len(keys) == 1:
            raise httpx2.ReadTimeout("answer lost", request=request)
        return reply(request, 200)

    c = client(lost_then_found)
    failed = c.post("/orders", json=ORDER).json()
    settled = c.post(failed["retry"])
    assert settled.status_code == 200
    assert settled.json()["status"] == "confirmed"
    assert keys == [failed["order_id"]] * 2
    assert c.post(failed["retry"]).json() == settled.json()
    assert len(keys) == 2, "a settled order must not ask for payment again"


@pytest.mark.parametrize(
    "bad",
    [
        {"customer_ref": "Jane Real"},
        {"currency": "XYZ"},
        {"lines": []},
        {"lines": [{"sku": "DEMO-MUG", "quantity": 0, "unit_price_minor": 1}]},
        {"lines": [{"sku": "bad sku", "quantity": 1, "unit_price_minor": 1}]},
        {"email": "unexpected"},
    ],
)
def test_bad_input_never_reaches_payments(bad: dict[str, Any]) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("payments must not be called")

    assert client(handler).post("/orders", json={**ORDER, **bad}).status_code == 422


def test_unknown_order() -> None:
    c = client(reply)
    assert c.get(f"/orders/{uuid.uuid4()}").status_code == 404
    assert c.post(f"/orders/{uuid.uuid4()}/payment").status_code == 404


def test_store_drops_the_oldest_when_full() -> None:
    store = OrderStore(capacity=2)
    orders = [new_order(OrderRequest.model_validate(ORDER)) for _ in range(3)]
    for order in orders:
        store.save(order)
    assert store.get(orders[0].id) is None
    store.save(orders[1])  # updating must not drop anything
    assert store.get(orders[1].id) == orders[1]
    assert store.get(orders[2].id) == orders[2]


@pytest.mark.parametrize("value", ["0", "-1", "31"])
def test_bad_timeout_stops_the_service(value: str) -> None:
    with pytest.raises(ValueError, match="PAYMENTS_TIMEOUT_SECONDS"):
        PaymentsSettings.from_env({"PAYMENTS_TIMEOUT_SECONDS": value})


def test_http_client_is_closed_at_shutdown() -> None:
    with client(reply) as c:
        assert c.post("/orders", json=ORDER).status_code == 201


def test_generated_orders_are_repeatable_and_valid() -> None:
    assert generate(7, 20) == generate(7, 20)
    assert generate(7, 20) != generate(8, 20)
    for order in generate(7, 200):
        OrderRequest.model_validate(order)
