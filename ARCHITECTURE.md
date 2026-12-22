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
- `app/models/` — SQLAlchemy ORM models (`User`, `Restaurant`, `Order`, `OrderItem`, `OrderStatusHistory`, `IdempotencyRecord`, `Payment`).
- `app/repositories/` — Database query helpers per domain.
- `app/services/` — Business rules, idempotency handling, payment verification, and state-machine enforcement.
- `app/api/` — HTTP routers for health, authentication, restaurants, orders, and payments.
- `migrations/` — Alembic schema migrations (`0001_create_users`, `0002_create_orders`, `0003_create_payments`).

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

- **Signed Webhook Verification:** `POST /api/payments/webhook` reads exact raw HTTP body bytes before JSON parsing, checks `t` within `PAYMENT_WEBHOOK_TOLERANCE_SECONDS`, and validates `v1` using `hmac.compare_digest` over `HMAC-SHA256(secret, "<t>.<raw_body>")`.
- **Idempotent Processing:** `payments.provider_event_id` has a unique constraint. Retries of an already recorded event return `already_processed` without modifying the order again.
- **Amount & State Validation:** On `payment.succeeded`, the order row is locked (`FOR UPDATE`), `amount == order.total` is verified, and `PENDING_PAYMENT -> PLACED` is committed atomically alongside the `Payment` and `OrderStatusHistory` rows.
