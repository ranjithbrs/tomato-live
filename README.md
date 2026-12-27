# Tomato Live

Backend service for food ordering, automated rider dispatch, and real-time delivery tracking built for AccioJob AI Open Round 2.

## Features

- **Role-Based JWT Authentication:** `CUSTOMER`, `RESTAURANT`, `RIDER`, and `ADMIN` roles with `bcrypt` password hashing and unified JSON error responses.
- **Order State Machine & Idempotency:** Enforces `PENDING_PAYMENT -> PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED` (plus role-scoped cancellation rules) and deduplicates `POST /api/orders` via `Idempotency-Key`.
- **Signed Payment Webhooks:** Verifies `X-Signature: t=<unix>,v1=<hex HMAC-SHA256>` over raw request bytes with replay-window protection and idempotent `provider_event_id` storage.
- **High-Frequency Rider Location:** Stores 5-second rider GPS pings in Redis GEO (`GEOADD` / `GEOSEARCH`) with automatic 60-second heartbeat expiration and throttled PostgreSQL `last_seen_at` sync.
- **Concurrency-Safe Dispatch Engine:** Uses a transactional outbox, Redis-backed async worker, 30-second offer timeout with next-rider fallback, consistent `FOR UPDATE` lock ordering, atomic capacity reservation, and partial unique indexes.
- **Realtime SSE Tracking & ETA:** Streams order status, live rider location, and Haversine-based estimated ETA over `GET /api/orders/{id}/track`.
- **Data-Grounded AI Support:** Answers delivery questions via `POST /api/support/ask` strictly from real backend tools (`get_order_status`, `get_rider_location`, `calculate_order_eta`, `classify_delay_reason`).
- **Evaluation Harness Support:** Flag-gated `POST /api/eval/actors` endpoint plus a 200-order / 100-rider load simulator script.

## Stack

- **API:** Python, FastAPI, Uvicorn
- **Database:** PostgreSQL, SQLAlchemy 2, Alembic
- **Cache & Geo:** Redis, Redis GEO, Redis Pub/Sub
- **Auth:** JWT (`PyJWT`), password hashing (`bcrypt`)
- **Realtime:** Server-Sent Events (SSE)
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

3. Copy the environment template:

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

6. (Optional) Seed demo accounts for manual Swagger testing:

```powershell
python -m scripts.seed_demo
```

7. Run the API server:

```powershell
uvicorn app.main:app --reload
```

Or run the standalone dispatch worker separately when `ENABLE_EMBEDDED_WORKER=false`:

```powershell
python -m app.workers.dispatch_worker
```

- Health check: `http://127.0.0.1:8000/health`
- OpenAPI docs: `http://127.0.0.1:8000/docs`

## Environment Variables

See `.env.example` for all supported variables:

- `APP_NAME` — Service name displayed in OpenAPI metadata.
- `APP_ENV` — Runtime environment (`development`, `test`, `production`).
- `DEBUG` — Enables debug mode when `true`.
- `DATABASE_URL` — PostgreSQL connection string (`postgresql+psycopg://...` or Neon URL).
- `REDIS_URL` — Redis connection URL (`redis://...` or `rediss://...` for Upstash).
- `JWT_SECRET_KEY` — Secret key used to sign and verify JWT access tokens.
- `JWT_ALGORITHM` — Signing algorithm (`HS256`).
- `ACCESS_TOKEN_EXPIRE_MINUTES` — Token lifetime in minutes.
- `PAYMENT_WEBHOOK_SECRET` — Secret for verifying `X-Signature` on `POST /api/payments/webhook` (use `whsec_aiopen_r2_test` for Round 2 evaluation).
- `PAYMENT_WEBHOOK_TOLERANCE_SECONDS` — Maximum allowed timestamp skew in seconds (default `300`).
- `RIDER_OFFLINE_SECONDS` — Heartbeat TTL after which a silent rider goes offline (default `60`).
- `RIDER_DB_SYNC_INTERVAL_SECONDS` — Minimum interval between PostgreSQL `last_seen_at` writes per rider (default `30`).
- `DISPATCH_RADIUS_KM` — Search radius for nearby online riders (default `5.0`).
- `OFFER_EXPIRY_SECONDS` — Delivery offer timeout in seconds (default `30`).
- `ENABLE_EMBEDDED_WORKER` — Runs the async queue worker inside FastAPI lifespan when `true`.
- `WORKER_POLL_INTERVAL_SECONDS` — Worker loop interval in seconds (default `1.0`).
- `AVERAGE_RIDER_SPEED_KMH` — Speed used for distance-based ETA estimates (default `25.0`).
- `SSE_KEEPALIVE_SECONDS` — Interval for SSE `: keepalive` comments (default `15.0`).
- `ENABLE_EVAL_ENDPOINTS` — Enables `POST /api/eval/actors` when `true` (default `false`).
- `RATE_LIMIT_ENABLED` — Enables Redis fixed-window rate limiting (default `true`).
- `RATE_LIMIT_AUTH_PER_MINUTE` — Per-IP limit on auth routes per minute (default `60`).
- `RATE_LIMIT_API_PER_MINUTE` — Per-actor limit on orders/support routes per minute (default `600`).

## Test Logins (seeded for live & local testing)

Password for all demo accounts: `DemoPassword123!`

| Role | Email | Notes |
| :--- | :--- | :--- |
| `CUSTOMER` | `customer@example.com` | Can place orders, track, and ask support |
| `RESTAURANT` | `restaurant@example.com` | Owns seeded `Tomato Spice Kitchen` |
| `RIDER` | `rider@example.com` | Seeded online rider (capacity `2`) |
| `ADMIN` | `admin@example.com` | Created via `python -m scripts.seed_demo` (local/DB seed) |

## API Contract

- `GET /` — Minimal status and API overview portal.
- `GET /health` — PostgreSQL and Redis readiness probe.
- `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me`
- `POST /api/restaurants`, `GET /api/restaurants`
- `POST /api/orders` (supports `Idempotency-Key` header), `GET /api/orders/{id}`, `POST /api/orders/{id}/status`
- `POST /api/payments/webhook` (`X-Signature: t=<unix>,v1=<hex>`)
- `POST /api/riders`, `GET /api/riders/me`, `POST /api/riders/{id}/location`
- `GET /api/riders/{id}/offers`, `POST /api/riders/{id}/offers/{offerId}/accept`, `POST /api/riders/{id}/offers/{offerId}/reject`
- `GET /api/orders/{id}/track` (SSE stream)
- `POST /api/support/ask`
- `POST /api/eval/actors` (requires `ENABLE_EVAL_ENDPOINTS=true`)
- `GET /api/dispatch/surge` — Live dispatch demand ratio and surge multiplier telemetry.

All errors follow one envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable explanation.",
    "details": null
  }
}
```

## Running Tests & Simulator

Run the automated test suite:

```powershell
pytest -v
```

Latest test result: **35 passed** (`tests/test_auth.py` 8, `tests/test_bonus_and_home.py` 4, `tests/test_dispatch.py` 4, `tests/test_eval.py` 2, `tests/test_health.py` 3, `tests/test_location.py` 3, `tests/test_orders.py` 5, `tests/test_payments.py` 4, `tests/test_tracking_and_support.py` 2) verified locally (with 31 tests also verified against live PostgreSQL 16 and `scripts/simulate_load.py --orders 200 --riders 100` completing with `158/200 offers accepted, 0 double assignments`). Live production verification against `https://tomato-live-api-h1wn.onrender.com` passed end-to-end across `/health`, `/docs`, `/api/dispatch/surge`, `/api/eval/actors`, idempotent order creation, HMAC-SHA256 payment webhook, async dispatch, rider accept, SSE tracking with ETA, AI support, and delivery completion.

Run the 200-order / 100-rider load simulator against a live server (with `ENABLE_EVAL_ENDPOINTS=true` and Redis/Postgres running):

```powershell
python -m scripts.simulate_load --base-url http://127.0.0.1:8000 --orders 200 --riders 100
```

## Deployment (Free Tier Through 31 Jan 2027)

Recommended free-tier stack (avoids Render's 30-day free PostgreSQL expiration):

- **PostgreSQL:** Neon free tier (`1 GB` storage, does not expire after 30 days)
- **Redis:** Upstash free tier (`250 MB`, `500k` commands/month, TLS `rediss://...`)
- **App + Embedded Worker:** Render Free Web Service using [`Dockerfile`](file:///c:/Users/B%20Ranjith/OneDrive/Desktop/tomato/Dockerfile) and [`render.yaml`](file:///c:/Users/B%20Ranjith/OneDrive/Desktop/tomato/render.yaml) with `ENABLE_EMBEDDED_WORKER=true`, `ENABLE_EVAL_ENDPOINTS=true`, and `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`.

**Deployment URL:** https://tomato-live-api-h1wn.onrender.com

## Feature Status

- **Phase 1 (Complete):** Project foundation, environment configuration, PostgreSQL/Redis connections, Alembic initialization, Docker Compose services, and `/health` endpoint.
- **Phase 2 (Complete):** `users` table migration, `bcrypt` password hashing, `PyJWT` access tokens, role-based access control, consistent error envelope, and auth endpoints.
- **Phase 3 (Complete):** Restaurants, orders, order items, status history audit log, `Idempotency-Key` deduplication, ownership checks, and enforced order state machine.
- **Phase 4 (Complete):** Signed payment webhook (`POST /api/payments/webhook`) with constant-time HMAC-SHA256 verification, replay window, unique `provider_event_id` idempotency, amount verification, and `PENDING_PAYMENT -> PLACED` transition.
- **Phase 5 (Complete):** `riders` table (`0004_create_riders`), Redis GEO ingestion (`POST /api/riders/{id}/location`), 60-second heartbeat TTL offline detection, and throttled PostgreSQL `last_seen_at` sync.
- **Phase 6 (Complete):** Transactional outbox (`outbox_events`), Redis dispatch queue worker (`app/workers/dispatch_worker.py`), 30-second offer expiry and fallback, `GET /api/riders/{id}/offers`, `POST /api/riders/{id}/offers/{offerId}/accept`, atomic capacity reservation/release, and concurrency race tests.
- **Phase 7 (Complete):** Distance/speed ETA estimate, SSE live tracking (`GET /api/orders/{id}/track`) over Redis Pub/Sub, and data-grounded AI support (`POST /api/support/ask`).
- **Phase 8 (Complete):** Evaluation seeding (`POST /api/eval/actors`), demo seed & 200-order/100-rider simulator scripts, deployment config (`Dockerfile`, `render.yaml`), and full documentation.
- **Bonus Features (Complete):** Redis fixed-window per-actor rate limiting (`429 RATE_LIMITED` with `X-RateLimit-*` headers), live dispatch surge telemetry (`GET /api/dispatch/surge`), and clean developer status portal at `GET /`.

## AI Usage Log

- **Phase 1:** Scaffolded FastAPI layout, Pydantic settings, SQLAlchemy/Redis helpers, Docker Compose config, Alembic setup, and health tests with AI assistance; verified with `pytest`.
- **Phase 2:** Implemented `User` model, `bcrypt` + `PyJWT` security module, unified exception handlers, auth routes, `0001_create_users` migration, and auth tests with AI assistance; verified with `pytest`.
- **Phase 3:** Implemented restaurant/order models, `0002_create_orders` migration, `Idempotency-Key` persistence, state-machine validation, ownership guards, and order tests with AI assistance; verified with `pytest`.
- **Phase 4:** Implemented `Payment` model, `0003_create_payments` migration, raw-body HMAC-SHA256 verification, replay protection, and webhook tests with AI assistance; verified with `pytest`.
- **Phase 5:** Implemented `Rider` model, `0004_create_riders` migration, Redis GEO + heartbeat TTL location store, throttled DB `last_seen_at` sync, and location tests with AI assistance; verified with `pytest`.
- **Phase 6:** Implemented `DispatchOffer` and `OutboxEvent` models (`0005_create_dispatch`), outbox publisher, async dispatch worker, atomic offer acceptance with consistent row locking and partial unique indexes, and concurrency race tests with AI assistance; verified with `pytest`.
- **Phase 7:** Implemented `eta_service`, Redis Pub/Sub SSE tracking (`GET /api/orders/{id}/track`), grounded AI support tools (`POST /api/support/ask`), and tracking/support tests with AI assistance; verified with `pytest`.
- **Phase 8:** Implemented `POST /api/eval/actors`, demo seed and load simulator scripts, `Dockerfile`/`render.yaml` deployment packaging, and evaluation tests with AI assistance; verified with `pytest`.
- **Bonus & Hardening:** Added `postgres://`/`postgresql://` driver normalization, Redis per-actor rate limiting, surge demand telemetry, and clean `GET /` status portal with AI assistance; verified with `pytest`.
