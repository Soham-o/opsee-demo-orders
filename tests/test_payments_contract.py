"""Holds this service to the interface that payments publishes.

contracts/payments-openapi.json is a copy of openapi.json from the payments repository.
"""

import json
import uuid
from pathlib import Path
from typing import Any

import httpx2
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from orders.app import PaymentsSettings, create_app
from orders.payments_client import PaymentReply, PaymentStatus
from orders.runtime import RuntimeSettings

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "payments-openapi.json"
SPEC: dict[str, Any] = json.loads(CONTRACT.read_text(encoding="utf-8"))
SCHEMAS = SPEC["components"]["schemas"]


def errors(schema: str, value: Any) -> list[str]:
    root = {"$ref": f"#/components/schemas/{schema}", "components": SPEC["components"]}
    validator = Draft202012Validator(root, format_checker=Draft202012Validator.FORMAT_CHECKER)
    return [error.message for error in validator.iter_errors(value)]


def test_what_we_send_is_accepted_by_the_contract() -> None:
    operation = SPEC["paths"]["/payments"]["post"]
    needed = {p["name"].lower() for p in operation["parameters"] if p.get("required")}
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        data = json.loads(request.content)
        answer = {
            "id": str(uuid.uuid4()),
            "status": "authorised",
            "created_at": "2026-01-01T00:00:00Z",
            **data,
        }
        assert errors("Payment", answer) == [], "the fake reply must match the contract too"
        return httpx2.Response(201, json=answer)

    app = create_app(
        RuntimeSettings("orders"),
        PaymentsSettings("http://payments.test"),
        transport=httpx2.MockTransport(handler),
    )
    line = {"sku": "DEMO-MUG", "quantity": 100, "unit_price_minor": 10_000}
    largest = {"customer_ref": "SYNTHETIC-A", "currency": "EUR", "lines": [line] * 50}
    assert TestClient(app).post("/orders", json=largest).status_code == 201
    assert errors("PaymentRequest", json.loads(sent[0].content)) == []
    assert needed <= {name.lower() for name in sent[0].headers}


def test_everything_we_read_is_promised_by_the_contract() -> None:
    assert set(PaymentReply.model_fields) <= set(SCHEMAS["Payment"]["required"])
    assert set(SCHEMAS["PaymentStatus"]["enum"]) == {status.value for status in PaymentStatus}


def test_the_validator_can_fail() -> None:
    assert errors("PaymentRequest", {"order_id": "x"})
