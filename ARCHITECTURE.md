# Tomato Live Architecture

## Overview

Tomato Live is structured as a modular monolith built on FastAPI, PostgreSQL, and Redis. Each domain keeps its data models, schemas, business rules, and HTTP handlers separated inside `app/` without splitting into premature microservices.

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

## Module Layout

- `app/main.py` — FastAPI application factory, router registration, global exception handlers, and optional embedded worker lifespan.
- `app/core/` — Typed config (`config.py`), SQLAlchemy setup (`database.py`), Redis client (`redis.py`), unified error handlers (`errors.py`), JWT/bcrypt security (`security.py`), and RBAC dependencies (`dependencies.py`).
- `app/models/` — SQLAlchemy ORM models (`User`, `Restaurant`, `Rider`, `Order`, `OrderItem`, `OrderStatusHistory`, `IdempotencyRecord`, `Payment`, `DispatchOffer`, `OutboxEvent`).
- `app/repositories/` — Database query helpers per domain.
- `app/services/` — Business rules, idempotency, payment verification, state machine, Redis GEO location, outbox publishing, dispatch engine, ETA estimation, SSE tracking, and AI support tools.
- `app/workers/dispatch_worker.py` — Async queue worker for outbox publishing, offer expiration, and nearest-rider offer creation.
- `app/api/` — HTTP routers for health, authentication, restaurants, orders, payments, riders, tracking, and support.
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

- **Transactional Outbox:** Marking an order `READY` writes an `ORDER_READY` row to `outbox_events` inside the same database transaction as the status update.
- **30-Second Offer Timeout:** The dispatch worker offers `READY` orders to the nearest eligible online rider (`active_orders_count < capacity`) with `expires_at = now + 30s`. Expired or rejected offers trigger re-dispatch to the next closest rider.
- **Preventing Double Assignment & Capacity Overflow:** Consistent row lock ordering (`Order -> Rider -> DispatchOffer` with `SELECT ... FOR UPDATE`), atomic `UPDATE riders SET active_orders_count = active_orders_count + 1 WHERE active_orders_count < capacity`, and partial unique indexes on `dispatch_offers` (`status = 'PENDING'` and `status = 'ACCEPTED'`).

## Realtime Tracking, ETA & AI Support (Phase 7)

- **SSE Tracking (`GET /api/orders/{id}/track`):** Verifies customer/admin ownership, immediately emits a `snapshot` event (supporting seamless reconnects), and streams `status_update` and `location_update` frames via Redis Pub/Sub channel `order:track:{order_id}`. Location updates only emit when an assigned rider moves >= 25m to keep stream traffic bounded.
- **Estimated ETA:** `compute_order_eta` calculates Haversine leg distance (`rider -> restaurant -> customer` before `PICKED_UP`, `rider -> customer` after `PICKED_UP`) divided by `AVERAGE_RIDER_SPEED_KMH`. All ETA responses set `is_estimate: true` and do not claim live road traffic accuracy.
- **Grounded AI Support (`POST /api/support/ask`):** Enforces customer ownership and answers strictly from four backend tools (`get_order_status`, `get_rider_location`, `calculate_order_eta`, `classify_delay_reason`). Missing rider locations or ETAs are reported explicitly rather than invented, and state-mutating requests are refused.
