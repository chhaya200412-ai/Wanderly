# Wanderly SQLAlchemy cutover patch

This patch replaces the API's data-access import with `backend.sql_db`, converts seeding,
and isolates both test suites with their own temporary `DATABASE_URL`.

## Apply
Copy `backend/sql_db.py`, `backend/main.py`, and `backend/seed.py` into your project's
`backend` folder, replacing `main.py` and `seed.py`. Replace the two test files at the
project root with the supplied versions.

Keep `backend/db.py` and `backend/wanderly.db` untouched as rollback artifacts.

## Important compatibility assumptions
The adapter expects the existing SQLAlchemy models in `backend/models.py` to expose:
- `User(id, username, password_hash, bio, created_at)`
- `Session(token, user_id, created_at, expires_at)`
- `Post(id, user_id, title, body, destination, category, tags, created_at, updated_at)`
- `Like(user_id, post_id)`, `Comment(id, post_id, user_id, body, created_at)`
- `Listing(id, destination, kind, name, description, price_text, affiliate_url, sponsored)`

The adapter uses `Base.metadata.create_all()` for local/test startup. Keep Alembic migrations
as the production schema-change mechanism; `create_all()` does not alter existing tables.

## PowerShell verification
```powershell
.env\Scripts\Activate.ps1
python tests_logic.py
python tests_api.py
python tests_config.py
python tests_health.py
alembic current
git diff --check
git status -sb
```

Run the tests from the project root. They set `DATABASE_URL` before importing the backend,
so they do not use `WANDERLY_DB` or touch `backend/wanderly.db`.


---

# Stage 1: configuration and production hardening

## Running

```powershell
copy .env.example .env          # local development only; .env is git-ignored
uvicorn backend.main:app --reload
```

Configuration lives in `backend/config.py`. Precedence: real environment variables, then `.env`
in the project root, then defaults. Invalid configuration stops startup with a message listing every
problem. See `.env.example` for every variable.

| Behaviour | development (default) | production |
|---|---|---|
| `DATABASE_URL` | optional (SQLite file) | **required** |
| Tables at startup | `create_all` | none; run `alembic upgrade head` |
| Demo seed data | on by default | **refused** (startup error) |
| `/docs`, `/redoc`, `/openapi.json` | on | off |
| 500 responses | include exception details | generic message + `request_id` |
| Validation (422) errors | full pydantic detail | `type`/`loc`/`msg` only |
| CORS | localhost:8000 by default | none unless `CORS_ORIGINS` is set; `*` refused |
| Logs | text | JSON, one object per line |
| `DB_ECHO` | allowed | refused |

## Endpoints for hosts and load balancers
* `GET /health` - liveness; always `{"status":"ok"}` while the process runs.
* `GET /ready` - readiness; checks the database answers and every table exists.
  `200 {"status":"ready","checks":{...}}` or `503 {"status":"not_ready","checks":{...}}`.

## Production checklist
1. Set `APP_ENV=production` and `DATABASE_URL` (PostgreSQL) as real environment variables.
2. `alembic upgrade head` (Alembic reads the same `DATABASE_URL`).
3. Start with `uvicorn backend.main:app --host 0.0.0.0 --port 8000` behind an HTTPS proxy.
4. Point the platform health check at `/health` and the readiness check at `/ready`.

## Rollback to the old SQLite layer
`backend/db.py` and `backend/wanderly.db` are untouched and still import on their own. They are
not wired into the app any more: `main.py` and `seed.py` use `sql_db.py`. To roll back, check out the
last commit before the cutover (`git checkout 562127c`, i.e. `57656ac^`) and keep
`backend/wanderly.db`. The `checkpoint/sqlalchemy-cutover` tag marks the SQLAlchemy side. Do not delete
the `.db` file: it is git-ignored, so git cannot restore it.
