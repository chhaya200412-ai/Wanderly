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
alembic current
git diff --check
git status -sb
```

Run the tests from the project root. They set `DATABASE_URL` before importing the backend,
so they do not use `WANDERLY_DB` or touch `backend/wanderly.db`.
