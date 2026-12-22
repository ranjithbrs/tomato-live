# Tomato Live

Backend service for food ordering, automated rider dispatch, and live delivery tracking.

## Stack

- **API:** Python, FastAPI, Uvicorn
- **Database:** PostgreSQL, SQLAlchemy 2, Alembic
- **Cache & Geo:** Redis, Redis GEO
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

5. Run the API server:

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

## Running Tests

```powershell
pytest
```

## Phase Progress

- **Phase 1 (Complete):** Project foundation, environment configuration, PostgreSQL/Redis connections, Alembic initialization, Docker Compose services, and `/health` endpoint.
- **Phase 2 (Next):** Authentication, role-based access control, and user models.
