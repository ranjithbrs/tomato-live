# Tomato Live Architecture

## Overview

Tomato Live is structured as a modular monolith built on FastAPI, PostgreSQL, and Redis. Each domain keeps its data models, schemas, business rules, and HTTP handlers separated inside `app/` without splitting into premature microservices.

```text
Client / Evaluation Harness
           |
           v
     FastAPI (app/api)
           |
           v
   Services (app/services)
      |              |
      v              v
PostgreSQL         Redis
(Source of truth)  (Live rider GEO, queues, short-lived state)
```

## Module Layout

- `app/main.py` — FastAPI application factory, router registration, and global exception handlers.
- `app/core/config.py` — Typed environment configuration via `pydantic-settings`.
- `app/core/database.py` — SQLAlchemy engine, `DeclarativeBase`, session dependency (`get_db`), and connectivity probe.
- `app/core/redis.py` — Shared Redis client and connectivity probe.
- `app/core/errors.py` — `AppError` domain exception and global handlers enforcing a single `{ "error": { "code", "message", "details" } }` envelope.
- `app/core/security.py` — `bcrypt` password hashing and `PyJWT` token creation/verification.
- `app/core/dependencies.py` — `get_current_user` and `require_roles(...)` authorization dependencies.
- `app/models/` — SQLAlchemy ORM models (`User`, `Restaurant`, `Order`, `OrderItem`, `OrderStatusHistory`, `IdempotencyRecord`).
- `app/repositories/` — Database query helpers per domain.
- `app/services/` — Business rules, idempotency handling, and state-machine enforcement.
- `app/api/` — HTTP routers for health, authentication, restaurants, and orders.
- `migrations/` — Alembic schema migrations (`0001_create_users`, `0002_create_orders`).

## Order Lifecycle & Idempotency (Phase 3)

```text
PENDING_PAYMENT --(verified payment webhook)--> PLACED
PLACED          --(restaurant)---------------> ACCEPTED
ACCEPTED        --(restaurant)---------------> READY
READY           --(assigned rider)-----------> PICKED_UP
PICKED_UP       --(assigned rider)-----------> DELIVERED
PENDING_PAYMENT / PLACED --(customer)--------> CANCELLED
PLACED / ACCEPTED        --(restaurant)------> CANCELLED
```

- **Payment Gate:** Orders start in `PENDING_PAYMENT`. Restaurants cannot move an order to `ACCEPTED` until payment verification succeeds and transitions the order to `PLACED`.
- **Idempotent Creation:** `POST /api/orders` hashes the canonical request body and stores a unique `(user_id, operation, idempotency_key)` row in `idempotency_records`. Repeating the same key and payload replays the original order; reusing the key with a different payload returns `409 IDEMPOTENCY_CONFLICT`.
- **Server-Side Totals:** `Order.total` is calculated from validated item quantities and prices on the server using `Numeric(10, 2)` precision.
