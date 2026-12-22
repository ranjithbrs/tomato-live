# Tomato Live Architecture

## Overview

Tomato Live is structured as a modular monolith built on FastAPI, PostgreSQL, and Redis. Each domain keeps its data models, schemas, business rules, and HTTP handlers separated inside `app/` without splitting into premature microservices.

```text
Client / Evaluation Harness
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
(Source of truth)  (Live rider GEO, heartbeats, dispatch queue)
```

## Module Layout

- `app/main.py` — FastAPI application factory, router registration, global exception handlers, and optional embedded worker lifespan.
- `app/core/` — Typed config (`config.py`), SQLAlchemy setup (`database.py`), Redis client (`redis.py`), unified error handlers (`errors.py`), JWT/bcrypt security (`security.py`), and RBAC dependencies (`dependencies.py`).
- `app/models/` — SQLAlchemy ORM models (`User`, `Restaurant`, `Rider`, `Order`, `OrderItem`, `OrderStatusHistory`, `IdempotencyRecord`, `Payment`, `DispatchOffer`, `OutboxEvent`).
- `app/repositories/` — Database query helpers per domain.
- `app/services/` — Business rules, idempotency, payment verification, state machine, Redis GEO location, outbox publishing, and dispatch engine.
- `app/workers/dispatch_worker.py` — Async queue worker for outbox publishing, offer expiration, and nearest-rider offer creation.
- `app/api/` — HTTP routers for health, authentication, restaurants, orders, payments, and riders.
- `migrations/` — Alembic schema migrations (`0001` through `0005`).

## Order Lifecycle & Payment Gate (Phases 3–4)

```text
PENDING_PAYMENT --(verified payment webhook)--> PLACED
PLACED          --(restaurant)---------------> ACCEPTED
ACCEPTED        --(restaurant)---------------> READY
READY           --(assigned rider)-----------> PICKED_UP
PICKED_UP       --(assigned rider)-----------> DELIVERED
PENDING_PAYMENT / PLACED --(customer)--------> CANCELLED
PLACED / ACCEPTED        --(restaurant)------> CANCELLED
```

## Location Architecture (Phase 5)

- **High-Frequency Writes in Redis:** Riders ping `POST /api/riders/{id}/location` every ~5 seconds. Each ping runs one pipelined Redis round-trip (`GEOADD riders:geo`, `SETEX rider:heartbeat:{id} 60`, `HSET rider:meta:{id}`).
- **60-Second Offline Detection:** Silent riders (>60s) lose their `rider:heartbeat:{id}` key and are filtered out of `GEOSEARCH` candidates.
- **Throttled PostgreSQL Sync:** PostgreSQL `riders.last_seen_at` is updated at most once every 30s or on offline-to-online transitions.

## Dispatch & Concurrency Strategy (Phase 6)

- **Transactional Outbox:** Marking an order `READY` writes an `ORDER_READY` row to `outbox_events` inside the same database transaction as the status update, guaranteeing no job is lost if Redis is temporarily unreachable.
- **30-Second Offer Timeout:** The dispatch worker offers `READY` orders to the nearest eligible online rider (`active_orders_count < capacity`, not previously offered for that order) with `expires_at = now + 30s`. Expired or rejected offers trigger re-dispatch to the next closest rider.
- **Preventing Double Assignment & Capacity Overflow:**
  1. **Consistent Lock Ordering:** Transactions lock rows in `Order -> Rider -> DispatchOffer` order via `SELECT ... FOR UPDATE`, eliminating lock-order deadlocks.
  2. **Atomic Capacity Reservation:** Acceptance executes `UPDATE riders SET active_orders_count = active_orders_count + 1 WHERE id = :id AND active_orders_count < capacity` and rejects if `rowcount != 1`. Delivery or cancellation decrements `active_orders_count`.
  3. **Database Constraints:** Partial unique indexes enforce at most one `PENDING` offer and at most one `ACCEPTED` offer per `order_id`, alongside `CHECK (active_orders_count <= capacity)` on `riders`.
- **Late Acceptance Handling:** If a rider accepts after the 30-second deadline (even before the background sweep runs), `accept_offer` detects `now > expires_at` under the lock, marks the offer `EXPIRED`, re-enqueues the order, and returns `409 OFFER_EXPIRED`.
