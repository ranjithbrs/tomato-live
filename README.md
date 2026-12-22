# Tomato Live

Backend service for food ordering, automated rider dispatch, and live delivery tracking.

## Stack

- **API:** Python, FastAPI, Uvicorn
- **Database:** PostgreSQL, SQLAlchemy 2, Alembic
- **Cache & Geo:** Redis, Redis GEO
- **Auth:** JWT (`PyJWT`), password hashing (`bcrypt`), role-based access control
- **Testing:** Pytest, HTTPX

## Local Setup

1. Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```powershell
pip install -r requirements.txt
```

3. Copy the environment template and adjust values as needed:

```powershell
Copy-Item .env.example .env
```

4. Start PostgreSQL and Redis (requires Docker Desktop running):

```powershell
docker compose up -d
```

5. Apply database migrations:

```powershell
alembic upgrade head
```

6. Run the API server:

```powershell
uvicorn app.main:app --reload
```

- Health check: `http://127.0.0.1:8000/health`
- OpenAPI docs: `http://127.0.0.1:8000/docs`

## Environment Variables

See `.env.example` for required keys:

- `APP_NAME` — Service name displayed in OpenAPI metadata.
- `APP_ENV` — Runtime environment (`development`, `test`, `production`).
- `DEBUG` — Enables debug mode when `true`.
- `DATABASE_URL` — PostgreSQL connection string (`postgresql+psycopg://...`).
- `REDIS_URL` — Redis connection URL (`redis://...`).
- `JWT_SECRET_KEY` — Secret key used to sign and verify JWT access tokens.
- `JWT_ALGORITHM` — Signing algorithm (`HS256`).
- `ACCESS_TOKEN_EXPIRE_MINUTES` — Token lifetime in minutes.
- `PAYMENT_WEBHOOK_SECRET` — Shared secret for verifying `X-Signature` on `POST /api/payments/webhook` (set to `whsec_aiopen_r2_test` for Round 2 evaluation).
- `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` — Maximum allowed clock skew/replay window in seconds (default `300`).
- `RIDER_OFFLINE_SECONDS` — Heartbeat TTL after which a silent rider is treated as offline (default `60`).
- `RIDER_DB_SYNC_INTERVAL_SECONDS` — Minimum interval between PostgreSQL `last_seen_at` writes per rider (default `30`).

## API Overview

### Health & Authentication

- `GET /health` — Verifies PostgreSQL and Redis readiness.
- `POST /api/auth/register` — Registers a `CUSTOMER`, `RESTAURANT`, or `RIDER` account.
- `POST /api/auth/login` — Verifies credentials and issues a Bearer JWT.
- `GET /api/auth/me` — Returns the authenticated user's profile.

### Restaurants, Orders & Payments

- `POST /api/restaurants` — Registers a restaurant profile (`RESTAURANT` or `ADMIN`).
- `GET /api/restaurants` — Lists active restaurants.
- `POST /api/orders` — Creates an order in `PENDING_PAYMENT` (`CUSTOMER`, supports `Idempotency-Key` header).
- `GET /api/orders/{id}` — Returns order details after ownership/assignment validation.
- `POST /api/orders/{id}/status` — Advances or cancels an order according to role and state-machine rules.
- `POST /api/payments/webhook` — Verifies `X-Signature: t=<unix>,v1=<hex HMAC-SHA256>` over raw request bytes and transitions paid orders to `PLACED` idempotently.

### Riders & Live Location

- `POST /api/riders` — Creates a rider profile for an authenticated `RIDER` user.
- `GET /api/riders/me` — Returns the authenticated rider's profile.
- `POST /api/riders/{id}/location` — Ingests GPS coordinates into Redis GEO and refreshes the 60-second online heartbeat.

All error responses follow one envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable explanation.",
    "details": null
  }
}
```

## Running Tests

```powershell
pytest
```

## Feature Status

- **Phase 1 (Complete):** Project foundation, environment configuration, PostgreSQL/Redis connections, Alembic initialization, Docker Compose services, and `/health` endpoint.
- **Phase 2 (Complete):** `users` table migration, `bcrypt` password hashing, `PyJWT` access tokens, role-based access control (`CUSTOMER`, `RESTAURANT`, `RIDER`, `ADMIN`), consistent error envelope, and auth endpoints.
- **Phase 3 (Complete):** Restaurants, orders, order items, status history audit log, `Idempotency-Key` deduplication, ownership checks, and enforced order state machine.
- **Phase 4 (Complete):** Signed payment webhook (`POST /api/payments/webhook`) with constant-time HMAC-SHA256 verification, replay window, unique `provider_event_id` idempotency, amount verification, and `PENDING_PAYMENT -> PLACED` transition.
- **Phase 5 (Complete):** `riders` table (`0004_create_riders`), Redis GEO ingestion (`POST /api/riders/{id}/location`), 60-second heartbeat TTL offline detection, and throttled PostgreSQL `last_seen_at` sync.
- **Phase 6 (Next):** Transactional outbox, Redis-backed dispatch worker, 30-second offer expiry, `GET /api/riders/{id}/offers`, `POST /api/riders/{id}/offers/{offerId}/accept`, and concurrency race tests.

## AI Usage Log

- **Phase 1:** Scaffolded FastAPI project layout, Pydantic settings, SQLAlchemy/Redis helpers, Docker Compose config, Alembic setup, and initial health tests with AI assistance; verified with `pytest`.
- **Phase 2:** Implemented `User` model, `bcrypt` + `PyJWT` security module, unified exception handlers, auth routes, `0001_create_users` migration, and auth test suite with AI assistance; verified with `pytest`.
- **Phase 3:** Implemented restaurant and order models, `0002_create_orders` migration, `Idempotency-Key` persistence, state-machine transition validation, ownership guards, and order tests with AI assistance; verified with `pytest`.
- **Phase 4:** Implemented `Payment` model, `0003_create_payments` migration, raw-body HMAC-SHA256 webhook verification, replay protection, and payment webhook tests with AI assistance; verified with `pytest`.
- **Phase 5:** Implemented `Rider` model, `0004_create_riders` migration, Redis GEO + heartbeat TTL location store, throttled DB `last_seen_at` sync, and location tests with AI assistance; verified with `pytest`.
