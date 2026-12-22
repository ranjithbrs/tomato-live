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
- `app/models/user.py` — `User` entity and `UserRole` enum (`CUSTOMER`, `RESTAURANT`, `RIDER`, `ADMIN`).
- `app/repositories/user_repository.py` — Database queries for user lookup and persistence.
- `app/services/auth_service.py` — Registration and credential verification rules.
- `app/api/health.py` & `app/api/auth.py` — HTTP endpoints for health checks and authentication.
- `migrations/` — Alembic schema migrations (`0001_create_users`).

## Authentication & Authorization Decisions

- **Bcrypt + PyJWT directly:** Uses `bcrypt` directly instead of `passlib` to avoid Python 3.14 compatibility issues, and `PyJWT` for stateless HS256 Bearer tokens carrying `sub` (user UUID) and `role`.
- **Self-registration guard:** Public `POST /api/auth/register` permits `CUSTOMER`, `RESTAURANT`, and `RIDER` roles and rejects `ADMIN` self-registration with `403`.
- **Portable role constraint:** `users.role` uses a non-native SQLAlchemy `Enum` with a database `CHECK` constraint so future migrations remain simple while invalid roles are still rejected at the database layer.
