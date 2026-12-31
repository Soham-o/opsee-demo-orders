# opsee-demo-orders

> **Part of the [OP.see platform](https://github.com/Soham-o/opsee).** OP.see decides whether a build may reach production, and keeps the proof.
>
> | Repository | Role |
> |---|---|
> | [opsee](https://github.com/Soham-o/opsee) | The control plane: checks evidence, applies the policy, asks people, deploys through Git, goes back |
> | [opsee-workflows](https://github.com/Soham-o/opsee-workflows) | The one trusted build: test, scan, publish, sign |
> | [opsee-demo-payments](https://github.com/Soham-o/opsee-demo-payments) | Demo service: payments |
> | **opsee-demo-orders** (you are here) | Demo service: orders, calls payments |
> | [opsee-gitops](https://github.com/Soham-o/opsee-gitops) | What should run in each environment. Argo CD follows it |

A small demo service that OP.see releases, deploys and rolls back. It handles **synthetic data only** and has no sign-in, so it must not face the internet.

```mermaid
flowchart LR
    code["This repository<br/>merge to main"] --> build["opsee-workflows<br/>test, scan, sign"] --> image["Signed image<br/>on GHCR"] --> opsee{"OP.see<br/>policy and approval"}
    opsee -- "digest" --> gitops["opsee-gitops"] --> cluster["Argo CD<br/>dev, staging, prod-sim"]
```

At run time, `orders` calls `payments` over HTTP and nothing else.

| Endpoint | Purpose |
|---|---|
| `POST /orders` | Create an order and ask `payments` to pay for it |
| `GET /orders/{id}` | Read an order |
| `POST /orders/{id}/payment` | Finish an order whose payment result is unknown |

**When `payments` does not answer clearly,** the order is saved as `payment_unknown` and the caller gets `503`. It is not reported as failed, because the payment may have happened. Retrying uses the same idempotency key, so it cannot pay twice while `payments` runs as one replica (see Limits there).

Synthetic orders: `python tools/generate_orders.py --seed 7 --count 3`

Every service also has `/healthz`, `/readyz`, `/version` and `/metrics`.

## What this repository proves

- **Honest about uncertainty.** If `payments` does not answer clearly, the order is neither confirmed nor failed; a retry with the same key settles it.
- **Contract tested.** What it sends and reads is checked against the interface that `payments` publishes.
- **One limit for the whole call,** even if every single step is fast.
- **Hard limits.** The image runs without root and read-only, with 96 MB of memory.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `PAYMENTS_URL` | `http://localhost:8081` | Where `payments` is |
| `PAYMENTS_TIMEOUT_SECONDS` | `2` | Limit for the whole call |
| `PORT` | `8080` | Listening port |
| `HOST` | `127.0.0.1` | Listening address; the image sets `0.0.0.0` |
| `FAULT_MODE` | `none` | **Test equipment.** `errors`, `slow` or `unhealthy` |
| `FAULT_DELAY_SECONDS` | `5` | Delay for `slow` |

An active fault is announced in the log, `/version`, a metric and a response header.

## Work on it

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt
ruff format --check . && ruff check . && mypy && pytest --cov
```

`./lock.sh` rebuilds the locked dependencies and ignores releases less than seven days old.


## Limits

Data is held in memory. It is lost on restart and **not shared between replicas**. Run one replica until it has shared storage.
