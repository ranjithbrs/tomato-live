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

## Module Layout (Phase 1)

- `app/main.py` — FastAPI application factory and router registration.
- `app/core/config.py` — Typed environment configuration via `pydantic-settings`.
- `app/core/database.py` — SQLAlchemy engine, `DeclarativeBase`, session dependency (`get_db`), and connectivity probe.
- `app/core/redis.py` — Shared Redis client and connectivity probe.
- `app/api/health.py` — `GET /health` readiness check verifying both PostgreSQL and Redis.
- `migrations/` — Alembic schema migration environment wired to `Base.metadata`.

Subsequent phases will populate `app/models`, `app/schemas`, `app/repositories`, `app/services`, and `app/workers`.
