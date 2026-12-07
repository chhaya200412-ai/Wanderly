# Wanderly
![CI](https://github.com/chhaya200412-ai/Wanderly/actions/workflows/ci.yml/badge.svg)

**Discover places through the people who've been there.**
Wanderly brings travellers together to share honest stories, hidden gems, local tips and real-world travel advice.

> Final-year undergraduate project · FastAPI · SQLAlchemy · PostgreSQL · AI-assisted travel insights

**Live demo:** https://YOUR-APP.onrender.com *(free tier: the first load can take about a minute while the server wakes up)*

![Home feed](docs/screenshots/01-home-feed.png)

---

## 1. What problem does it solve?

Travel advice online is scattered across forums, reviews and social media, and much of it is either sponsored or out of date. Wanderly is a single community journal where travellers post short, practical notes about a destination (what things really cost, what to avoid, when to go) and where other travellers can search, filter, like and discuss them.

Two layers sit on top of the community content:

- **AI assistance.** The app suggests a category and tags for a new post, and summarises everything the community has said about a destination (top tips, common mistakes, best season, budget range).
- **Commercial layer.** Curated listings (stays, tours, gear) appear beside destination pages. Sponsored items are always labelled and use `rel="sponsored"` links.

## 2. Features

| Area | What it does |
|---|---|
| Accounts | Sign up, log in, log out; passwords hashed with salted PBKDF2; server-side sessions that expire |
| Travel notes | Create, read, edit and delete posts; only the author can change their own post |
| Community | Like/unlike posts, comment, delete your own comments |
| Discovery | Full-text-style search (title, body, tags), destination filter, nine travel-mood categories |
| AI tagging | "Suggest tags" proposes a category and 3–5 tags while writing a post |
| AI destination summary | "Community intelligence" panel built only from posts about the selected destination |
| Commercial layer | Listings per destination, with clear *Sponsored* labelling |
| Operations | `/health` and `/ready` probes, request IDs, structured logs, rate limiting, production safety checks |

### Screenshots

| | |
|---|---|
| ![Sign in](docs/screenshots/02-login.png) **Sign up / log in** | ![Composer](docs/screenshots/03-composer-ai-tags.png) **Writing a post with AI tag suggestions** |
| ![Destination panel](docs/screenshots/04-destination-summary.png) **Destination summary and listings** | ![Comments](docs/screenshots/05-comments-likes.png) **Likes and comments** |
| ![Search](docs/screenshots/06-search-filters.png) **Search and category filters** | ![Mobile](docs/screenshots/07-mobile.png) **Responsive mobile layout** |

---

## 3. Architecture

```mermaid
flowchart LR
    B[Browser<br/>HTML + vanilla JS] -->|JSON over HTTPS<br/>Bearer session token| A[FastAPI app<br/>backend/main.py]
    A --> M[Middleware<br/>request id, security headers,<br/>structured logs, CORS]
    A --> R[Rate limiter<br/>+ summary cache]
    A --> D[Data layer<br/>sql_db.py - SQLAlchemy 2]
    D --> P[(PostgreSQL<br/>SQLite in development)]
    A --> AI[AI module<br/>ai.py]
    AI -->|if API key is set| L[Claude API]
    AI -->|otherwise or on error| RB[Rule-based tagger<br/>and summariser]
    AL[Alembic migrations] --> P
```

The FastAPI process serves both the JSON API and the static frontend, so the whole product deploys as one web service plus one database.

### Data model

```mermaid
erDiagram
    USERS ||--o{ POSTS : writes
    USERS ||--o{ COMMENTS : writes
    USERS ||--o{ LIKES : gives
    USERS ||--o{ SESSIONS : has
    POSTS ||--o{ COMMENTS : receives
    POSTS ||--o{ LIKES : receives
    LISTINGS {
        int id
        string destination
        string kind
        string name
        bool sponsored
        text affiliate_url
    }
    POSTS {
        int id
        string title
        text body
        string destination
        string category
        text tags
    }
```

Likes use a composite primary key `(user_id, post_id)`, so a user can like a post only once by construction.

### Project structure

```
backend/
  main.py          routes, request models, app factory
  sql_db.py        all database access (SQLAlchemy 2.0)
  models.py        ORM models
  database.py      engine and session setup
  config.py        validated settings from environment / .env
  hardening.py     middleware, error handlers, health checks, CORS
  logging_config.py structured logging with request ids
  ratelimit.py     in-memory sliding-window rate limiter
  security.py      password hashing, session tokens
  ai.py            LLM calls, rule-based fallback, summary cache
  seed.py          demo data for development
  db.py            legacy raw-SQLite layer, kept only as a rollback path
frontend/          index.html, app.js, style.css
migrations/        Alembic migration scripts
tests_*.py         four test suites (see section 6)
```

---

## 4. Key design decisions

| Decision | Why |
|---|---|
| **SQLAlchemy 2 + Alembic** instead of raw SQL | One data layer that runs on SQLite locally and PostgreSQL in production, with versioned schema changes. The earlier raw-SQLite layer was kept for rollback during the migration and tagged in git (`checkpoint/sqlalchemy-cutover`). |
| **Server-side session tokens** instead of JWT | Sessions can be revoked on logout and expire in the database. There is no signing secret to leak, and tokens travel in an `Authorization` header, so CSRF protection is not needed. |
| **AI with a transparent fallback** | If no API key is set, or the API fails, a rule-based tagger and summariser take over. The demo always works offline, and every AI result carries a `source` field (`llm` or `rules`) that the UI shows to the user. |
| **Summaries grounded in posts only** | The prompt instructs the model to use only the supplied posts and to answer "Not mentioned" otherwise, which limits invented advice. |
| **Fail-fast configuration** | Invalid settings stop startup with a list of every problem. Production refuses unsafe combinations: demo seeding, wildcard CORS, SQL echo, missing `DATABASE_URL`. |
| **Cost and abuse controls** | AI summaries are cached per destination and invalidated when its posts change; AI and login endpoints are rate limited. |
| **Single-query feed** | Like counts, comment counts and the viewer's like flag are computed with correlated subqueries, so loading a feed does not issue several queries per post. |
| **Vanilla JS frontend** | No build step; all user content is HTML-escaped before rendering. |

## 5. Security measures

- Passwords: PBKDF2-HMAC-SHA256, random 16-byte salt, constant-time comparison.
- Sessions: random 256-bit tokens, expiry enforced on every request, expired rows purged at startup.
- Authorisation checks on every write (post and comment ownership return `403`).
- Input validation with Pydantic (lengths, allowed characters, blank-text rejection); search input is escaped so `%` and `_` are treated literally.
- Output escaping in the UI; security headers (`nosniff`, frame denial, referrer policy, HSTS in production).
- Production error responses are generic and carry only a request id; stack traces stay in server logs. Logs never contain passwords, tokens or query strings.
- CORS is off unless origins are configured explicitly.
- Rate limits: 20 login/signup attempts per minute per IP, 20 tag suggestions per minute per user, 40 summaries per minute per IP.

---

## 6. Testing

Four runnable suites, each using its own temporary database:

| Suite | Checks | Covers |
|---|---|---|
| `tests_logic.py` | assertions | data layer, password hashing, AI fallback, rate limiter |
| `tests_api.py` | 45 | every endpoint, ownership rules, search, cascade deletes, caching |
| `tests_config.py` | 62 | environment parsing, production safety rules, secret redaction |
| `tests_health.py` | 64 | health/readiness, error formats, logging, CORS, session lifecycle |

```powershell
python tests_logic.py; python tests_api.py; python tests_config.py; python tests_health.py
```

![All tests passing](docs/screenshots/08-tests-passing.png)

---

## 7. Running it locally

Requirements: Python 3.11+.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env
uvicorn backend.main:app --reload
```

Open http://localhost:8000. Interactive API docs are at `/docs` in development. Demo accounts (development only): `aarav`, `meera`, `kabir`, password `demo1234`.

### Configuration

Settings come from environment variables, then `.env`, then defaults. See `.env.example` for all of them.

| Variable | Purpose | Default |
|---|---|---|
| `APP_ENV` | `development`, `test` or `production` | `development` |
| `DATABASE_URL` | Database connection; required in production | SQLite file |
| `SESSION_TTL_SECONDS` | Login lifetime | 30 days |
| `ANTHROPIC_API_KEY` | Enables LLM-based AI features; leave empty for the rule-based fallback | empty |
| `AI_MODEL` | Model used for AI features | see `.env.example` |
| `CORS_ORIGINS` | Allowed cross-origin browser origins | none in production |
| `LOG_LEVEL`, `LOG_FORMAT` | Logging detail and format | `INFO`; JSON in production |

## 8. Deployment

Deployed as one web service plus a PostgreSQL database.

1. Set `APP_ENV=production` and `DATABASE_URL` (PostgreSQL) as real environment variables.
2. Apply the schema: `alembic upgrade head`.
3. Start: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'`
4. Point the platform health check at `/health`; `/ready` additionally verifies the database and schema.

Reference deployment: Render (web service) and Neon (PostgreSQL), both on free tiers.

![Deployed application](docs/screenshots/09-deployed.png)

## 9. Limitations and future work

Stated honestly so the scope is clear:

- Rate limiting and the summary cache are in-process memory; running several workers would need a shared store such as Redis.
- There is no email verification, password reset or content moderation (report/flag) yet.
- The feed returns the latest 100 posts; pagination and PostgreSQL full-text search would be the next scalability steps.
- Destinations are matched by name; a normalised destinations table would handle spelling variants.
- Affiliate links are placeholders; click tracking and an admin interface for listings are not built.
- Session tokens are stored as issued; hashing them at rest would add defence in depth.
