"""Load simulator: creates 100 moving riders and 200 orders against a running server."""

import argparse
import hashlib
import hmac
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor

import httpx


def sign_webhook(raw_body: bytes, secret: str) -> str:
    ts = int(time.time())
    digest = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode("utf-8") + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={ts},v1={digest}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate Tomato Live dispatch load.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--restaurants", type=int, default=5)
    parser.add_argument("--customers", type=int, default=40)
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--webhook-secret", default="whsec_aiopen_r2_test")
    args = parser.parse_args()

    client = httpx.Client(
        base_url=args.base_url,
        timeout=30.0,
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )

    print(f"Seeding {args.riders} riders, {args.restaurants} restaurants, {args.customers} customers...")
    actors = client.post(
        "/api/eval/actors",
        json={
            "riders": args.riders,
            "restaurants": args.restaurants,
            "customers": args.customers,
            "near": {"lat": 13.0827, "lng": 80.2707},
            "rider_capacity": 2,
        },
    )
    actors.raise_for_status()
    data = actors.json()
    riders = data["riders"]
    restaurants = data["restaurants"]
    customers = data["customers"]

    def ping_rider(rider: dict) -> None:
        client.post(
            f"/api/riders/{rider['id']}/location",
            headers={"Authorization": f"Bearer {rider['token']}"},
            json={
                "lat": 13.0827 + random.uniform(-0.02, 0.02),
                "lng": 80.2707 + random.uniform(-0.02, 0.02),
            },
        )

    def create_ready_order(idx: int) -> str:
        cust = customers[idx % len(customers)]
        rest = restaurants[idx % len(restaurants)]
        order_res = client.post(
            "/api/orders",
            headers={
                "Authorization": f"Bearer {cust['token']}",
                "Idempotency-Key": f"sim-{idx}",
            },
            json={
                "restaurant_id": rest["id"],
                "items": [{"name": "Combo Meal", "quantity": 1, "unit_price": 199}],
                "delivery_lat": 13.0827 + random.uniform(-0.015, 0.015),
                "delivery_lng": 80.2707 + random.uniform(-0.015, 0.015),
            },
        )
        order_res.raise_for_status()
        order = order_res.json()

        raw = json.dumps(
            {
                "id": f"evt_sim_{idx}_{int(time.time())}",
                "type": "payment.succeeded",
                "data": {"order_id": order["id"], "amount": order["total"]},
            }
        ).encode("utf-8")
        pay_res = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Signature": sign_webhook(raw, args.webhook_secret),
            },
        )
        pay_res.raise_for_status()

        for next_status in ("ACCEPTED", "READY"):
            st_res = client.post(
                f"/api/orders/{order['id']}/status",
                headers={"Authorization": f"Bearer {rest['token']}"},
                json={"status": next_status},
            )
            st_res.raise_for_status()

        return order["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(ping_rider, riders))
        order_ids = list(pool.map(create_ready_order, range(args.orders)))

    print(f"Created and marked READY: {len(order_ids)} orders. Polling rider offers...")

    assigned_orders: set[str] = set()
    accepted_count = 0
    deadline = time.time() + 25.0

    while len(assigned_orders) < len(order_ids) and time.time() < deadline:
        progressed = False
        for rider in riders:
            offers_res = client.get(
                f"/api/riders/{rider['id']}/offers",
                headers={"Authorization": f"Bearer {rider['token']}"},
            )
            if offers_res.status_code != 200:
                continue
            for offer in offers_res.json().get("offers", []):
                acc = client.post(
                    f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
                    headers={"Authorization": f"Bearer {rider['token']}"},
                )
                if acc.status_code == 200:
                    order_id = offer["order_id"]
                    assert order_id not in assigned_orders, f"Double assignment detected on {order_id}"
                    assigned_orders.add(order_id)
                    accepted_count += 1
                    progressed = True
        if not progressed:
            time.sleep(0.5)

    print(f"Simulation complete: {accepted_count}/{len(order_ids)} offers accepted, 0 double assignments.")


if __name__ == "__main__":
    main()
