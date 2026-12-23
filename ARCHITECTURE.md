# Tomato Live Architecture

## Overview

Tomato Live is structured as a modular monolith built on FastAPI, PostgreSQL, and Redis. It keeps domain boundaries separated inside `app/` while deploying cleanly as one container with an optional standalone or embedded dispatch worker.

```text
Client / Evaluation Harness
           |
           +---> SSE Stream (GET /api/orders/{id}/track) <--- Redis Pub/Sub
           |
           v
     FastAPI (app/api)
           |
           +---> Outbox + Redis Queue (queue:dispatch) ---> Dispatch Worker (app/workers)
           |                                                       |
           v                                                       v
   Services (app/services) <---------------------------------------+
      |              |
      v              v
PostgreSQL         Redis
(Source of truth)  (Live rider GEO, heartbeats, pub/sub, queue)
```

## Module Responsibilities

- `app/main.py` — Application factory, router registration, unified error handlers, and optional embedded worker lifespan.
- `app/core/` — Configuration (`config.py`), SQLAlchemy engine/sessions (`database.py`), Redis client (`redis.py`), error envelope (`errors.py`), JWT/bcrypt security (`security.py`), and RBAC dependencies (`dependencies.py`).
- `app/models/` — Relational schema (`User`, `Restaurant`, `Rider`, `Order`, `OrderItem`, `OrderStatusHistory`, `IdempotencyRecord`, `Payment`, `DispatchOffer`, `OutboxEvent`).
- `app/repositories/` — Data access queries and row-locking queries.
- `app/services/` — Business rules across auth, restaurants, orders, payments, rider location, outbox, dispatch, ETA, SSE tracking, AI support, and evaluation actor seeding.
- `app/workers/dispatch_worker.py` — Queue-driven worker publishing outbox events, expiring 30-second offers, and creating nearest-rider offers.
- `app/api/` — HTTP and SSE endpoints.
- `migrations/` — Alembic versioned schema migrations (`0001` through `0005`).

## Database Relationships

- `users (1) -> (0..N) restaurants` (`restaurants.owner_id`)
- `users (1) -> (0..1) riders` (`riders.user_id`, unique)
- `users (1) -> (0..N) orders` (`orders.customer_id`)
- `restaurants (1) -> (0..N) orders` (`orders.restaurant_id`)
- `riders (1) -> (0..N) orders` (`orders.assigned_rider_id`)
- `orders (1) -> (1..N) order_items` & `order_status_history`
- `orders (1) -> (0..N) payments` (`payments.provider_event_id` unique)
- `orders (1) -> (0..N) dispatch_offers` (partial unique indexes for `PENDING` and `ACCEPTED`)
- `users (1) -> (0..N) idempotency_records` (unique `(user_id, operation, idempotency_key)`)

## Order Lifecycle & Payment Workflow

```text
PENDING_PAYMENT --(verified payment webhook)--> PLACED
PLACED          --(restaurant)---------------> ACCEPTED
ACCEPTED        --(restaurant)---------------> READY
READY           --(assigned rider)-----------> PICKED_UP
PICKED_UP       --(assigned rider)-----------> DELIVERED
PENDING_PAYMENT / PLACED --(customer)--------> CANCELLED
PLACED / ACCEPTED        --(restaurant)------> CANCELLED
```

- `POST /api/payments/webhook` reads exact raw body bytes, checks timestamp skew (`<= 300s`), verifies `X-Signature` using `hmac.compare_digest`, enforces `amount == order.total`, and commits `Payment`, `Order.status = PLACED`, and `OrderStatusHistory` atomically.

## Dispatch & Concurrency Strategy

- **Transactional Outbox:** Transitioning an order to `READY` writes an `ORDER_READY` row to `outbox_events` in the same database transaction, preventing lost jobs if Redis is briefly unreachable.
- **Offer Lifecycle & Timeout:** The worker selects the nearest online rider via Redis GEO who has `active_orders_count < capacity` and no prior offer for the order, creating a `PENDING` offer expiring in 30 seconds. Expired or rejected offers re-enqueue the order for the next closest rider.
- **Preventing Double Assignment & Capacity Overflow:**
  1. Consistent lock order (`Order -> Rider -> DispatchOffer` via `SELECT ... FOR UPDATE`) eliminates deadlocks.
  2. `accept_offer` executes `UPDATE riders SET active_orders_count = active_orders_count + 1 WHERE id = :id AND active_orders_count < capacity` and aborts if `rowcount != 1`.
  3. PostgreSQL partial unique indexes enforce at most one `PENDING` offer and at most one `ACCEPTED` offer per `order_id`, backed by `CHECK (active_orders_count <= capacity)` on `riders`.
  4. Late acceptances (`now > expires_at`) are rejected with `409 OFFER_EXPIRED`, mark the offer `EXPIRED`, and re-queue the order.

## Location, Tracking & AI Support

- **Location Scaling:** 5-second GPS pings write only to Redis (`GEOADD`, `SETEX` 60s TTL heartbeat, `HSET` metadata) in a single pipeline, syncing `riders.last_seen_at` to PostgreSQL at most once every 30s.
- **SSE Tracking & ETA:** `GET /api/orders/{id}/track` verifies ownership, emits a `snapshot` immediately on connect/reconnect, and streams `status_update` / `location_update` events from Redis Pub/Sub alongside Haversine/speed ETA estimates (`is_estimate: true`).
- **AI Support:** `POST /api/support/ask` enforces customer ownership and answers strictly from `get_order_status`, `get_rider_location`, `calculate_order_eta`, and `classify_delay_reason`.

## Technical Trade-Offs

- **Modular Monolith vs. Microservices:** Chosen to ship reliably in 5 days with ACID transactions across orders, outbox, and dispatch while keeping a standalone worker entrypoint ready to scale horizontally.
- **Embedded Worker Flag + Wake Signal:** `ENABLE_EMBEDDED_WORKER=true` allows single-container free-tier deployment (Render) and uses an in-process wake event + throttled idle sweeps to stay well inside Upstash Redis's free-tier command quota.
- **Haversine ETA vs. External Routing API:** Keeps ETA fast, free, and dependency-free while explicitly labeling all ETAs as estimates.
