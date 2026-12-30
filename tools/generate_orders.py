"""Print synthetic orders as JSON lines. The same seed always gives the same orders.

python tools/generate_orders.py --seed 7 --count 3
"""

import argparse
import json
import random
from typing import Any

PRODUCTS = {
    "DEMO-MUG": 499,
    "DEMO-LAMP": 2499,
    "DEMO-CHAIR": 7999,
    "DEMO-DESK": 9999,
}


def generate(seed: int, count: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311  # test data, not security
    orders = []
    for _ in range(count):
        skus = rng.sample(sorted(PRODUCTS), k=rng.randint(1, 3))
        orders.append(
            {
                "customer_ref": f"SYNTHETIC-CUSTOMER-{rng.randint(1, 9999):04d}",
                "currency": rng.choice(["INR", "USD", "EUR"]),
                "lines": [
                    {
                        "sku": sku,
                        "quantity": rng.randint(1, 5),
                        "unit_price_minor": PRODUCTS[sku],
                    }
                    for sku in skus
                ],
            }
        )
    return orders


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--count", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.count <= 1000:
        parser.error("--count must be between 1 and 1000")
    for order in generate(args.seed, args.count):
        print(json.dumps(order))


if __name__ == "__main__":
    main()
