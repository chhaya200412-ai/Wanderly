"""Health, error-handling, logging, CORS and lifecycle tests.
Run from the project root:  python tests_health.py
Uses a temporary database and ignores any local .env file."""
import io
import json
import os
import re
import tempfile
import warnings
from datetime import datetime, timedelta, timezone

warnings.filterwarnings("ignore")
TMP = tempfile.mkdtemp()
DB_URL = "sqlite:///" + os.path.join(TMP, "health_test.db").replace("\\", "/")
os.environ["DATABASE_URL"] = DB_URL
os.environ["WANDERLY_ENV_FILE"] = ""          # never read a developer's .env during tests
os.environ["LOG_LEVEL"] = "WARNING"           # keep the console quiet for the default app
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("APP_ENV", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

import backend.main as main_module  # noqa: E402
from backend import database, sql_db as db  # noqa: E402
from backend.config import load_settings  # noqa: E402
from backend.logging_config import configure_logging  # noqa: E402
from backend.main import app, create_app  # noqa: E402
from backend.models import Session as LoginSession  # noqa: E402

passed = 0


def check(name, cond):
    global passed
    assert cond, f"FAILED: {name}"
    passed += 1
    print(f"  ok  {name}")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def build(**kw):
    """A fresh app with its own settings and an in-memory log buffer."""
    env = {"WANDERLY_ENV_FILE": "", "DATABASE_URL": DB_URL, "LOG_LEVEL": "INFO", **{k: str(v) for k, v in kw.items()}}
    settings = load_settings(env)
    a = create_app(settings)
    buf = io.StringIO()
    configure_logging(settings, buf)

    def boom():
        raise RuntimeError("db password=hunter2 at /srv/wanderly/secret.py")

    def db_down():
        raise OperationalError("SELECT 1", {}, Exception("could not connect: password=hunter2"))

    a.add_api_route("/boom", boom)
    a.add_api_route("/db-down", db_down)
    return a, settings, buf


def log_lines(buf):
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


PROD = dict(APP_ENV="production")
LEAKY = ("Traceback", "hunter2", "RuntimeError", "secret.py", "/srv/wanderly")

# ------------------------------------------------------------------ development app
print("Health endpoints (default development app)")
with TestClient(app, raise_server_exceptions=False) as c:
    r = c.get("/health")
    check("/health is 200 {'status': 'ok'}", r.status_code == 200 and r.json() == {"status": "ok"})
    r = c.get("/ready")
    check("/ready is 200 with database and schema ok",
          r.status_code == 200 and r.json() == {"status": "ready", "checks": {"database": "ok", "schema": "ok"}})
    check("HEAD works for load balancers", c.head("/health").status_code == 200 and c.head("/ready").status_code == 200)
    check("/health does not need a login", c.get("/health").status_code == 200)

    print("Request id, security headers, caching")
    r = c.get("/api/categories")
    check("response carries a generated request id", re.fullmatch(r"[0-9a-f]{32}", r.headers.get("x-request-id", "")) is not None)
    check("a valid incoming X-Request-ID is kept", c.get("/health", headers={"X-Request-ID": "abc-123.x"}).headers["x-request-id"] == "abc-123.x")
    bad = c.get("/health", headers={"X-Request-ID": "bad id!<script>"}).headers["x-request-id"]
    check("an unsafe incoming X-Request-ID is replaced", re.fullmatch(r"[0-9a-f]{32}", bad) is not None)
    check("nosniff / frame / referrer headers set",
          r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
          and "referrer-policy" in r.headers)
    check("API responses are not cacheable", r.headers.get("cache-control") == "no-store")
    check("HSTS is not sent in development", "strict-transport-security" not in r.headers)
    check("static files stay cacheable", "no-store" not in c.get("/static/style.css").headers.get("cache-control", ""))

    print("Existing error formats are preserved")
    check("401 body unchanged", c.get("/api/me").json() == {"detail": "Please log in first"})
    check("404 body unchanged", c.get("/api/posts/999999").json() == {"detail": "Post not found"})
    check("unknown route -> FastAPI 404", c.get("/nope").json() == {"detail": "Not Found"})
    r = c.post("/api/signup", json={"username": "a b!", "password": "123"})
    detail = r.json()["detail"]
    check("dev 422 keeps the full pydantic detail", r.status_code == 422 and "input" in detail[0])
    check("API docs are served in development", c.get("/docs").status_code == 200 and c.get("/openapi.json").status_code == 200)

    print("Preflight / CORS (development defaults)")
    pre = c.options("/api/posts", headers={"Origin": "http://localhost:8000", "Access-Control-Request-Method": "POST",
                                           "Access-Control-Request-Headers": "authorization,content-type"})
    check("localhost origin allowed", pre.status_code == 200 and pre.headers.get("access-control-allow-origin") == "http://localhost:8000")
    pre = c.options("/api/posts", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    check("other origins refused", "access-control-allow-origin" not in pre.headers)

# ------------------------------------------------------------ development 500s
print("Development error detail")
dev_app, dev_settings, dev_buf = build(APP_ENV="development")
with TestClient(dev_app, raise_server_exceptions=False) as c:
    r = c.get("/boom")
    body = r.json()
    check("dev 500 is JSON with debug info", r.status_code == 500 and body["detail"] == "Internal server error"
          and body["debug"]["type"] == "RuntimeError" and "hunter2" in body["debug"]["message"]
          and any("boom" in line for line in body["debug"]["traceback"]))
    check("dev 500 still carries the request id", body["request_id"] == r.headers["x-request-id"])

# ------------------------------------------------------------- production app
print("Production error handling")
prod_app, prod_settings, buf = build(**PROD)
with TestClient(prod_app, raise_server_exceptions=False) as c:
    r = c.get("/boom")
    boom_rid = r.headers["x-request-id"]
    check("500 is generic JSON", r.status_code == 500 and r.json()["detail"] == "Internal server error")
    check("500 body has only detail + request_id", set(r.json()) == {"detail", "request_id"})
    check("no stack trace, message, path or secret in the response", not any(s in r.text for s in LEAKY))
    check("500 request id matches the header", r.json()["request_id"] == r.headers["x-request-id"])
    check("500 still gets security headers", r.headers["x-content-type-options"] == "nosniff")

    r2 = c.get("/db-down")
    check("database operational errors become a generic 503",
          r2.status_code == 503 and r2.json()["detail"] == "Service temporarily unavailable"
          and not any(s in r2.text for s in LEAKY))

    r = c.post("/api/signup", json={"username": "a b!", "password": "123"})
    detail = r.json()["detail"]
    check("prod 422 keeps status and the type/loc/msg shape",
          r.status_code == 422 and all(set(e) == {"type", "loc", "msg"} for e in detail))
    check("prod 422 does not echo submitted input", "123" not in r.text and "input" not in r.text)
    check("frontend can still join the messages", "; ".join(e["msg"] for e in detail) != "")

    check("docs and schema are off in production",
          all(c.get(p).status_code == 404 for p in ("/docs", "/redoc", "/openapi.json")))
    r = c.get("/api/categories")
    check("HSTS is sent in production", r.headers.get("strict-transport-security") == "max-age=31536000")

    print("Structured logging (production, JSON)")
    c.post("/api/signup", json={"username": "logtest", "password": "pw-never-log-1"})
    token = c.post("/api/login", json={"username": "logtest", "password": "pw-never-log-1"}).json()["token"]
    c.get("/api/me", headers=auth(token))
    c.get("/api/posts?q=supersecretquery")
    c.get("/health")
    lines = log_lines(buf)                       # raises if any line is not valid JSON
    check("every log line is valid JSON with ts/level/logger/message/request_id",
          lines and all({"ts", "level", "logger", "message", "request_id"} <= set(l) for l in lines))
    requests_logged = [l for l in lines if l["message"] == "request"]
    check("each request is logged with method, path, status, duration",
          requests_logged and all({"method", "path", "status", "duration_ms"} <= set(l) for l in requests_logged))
    check("500s are logged at ERROR with the traceback server-side",
          any(l["message"] == "unhandled_exception" and l["level"] == "ERROR" and "RuntimeError" in l.get("exception", "") for l in lines))
    check("the 500's log entries carry the same request id as its response",
          any(l["message"] == "unhandled_exception" and l["request_id"] == boom_rid for l in lines)
          and any(l["message"] == "request" and l["path"] == "/boom" and l["status"] == 500 and l["request_id"] == boom_rid for l in lines))
    check("health probes are not logged at INFO", not any(l["path"] == "/health" for l in requests_logged))
    # The in-process test client (httpx) logs its own outgoing URLs on the shared root handler;
    # that is client-side noise, not the server, so only server-side loggers are inspected.
    text = "\n".join(json.dumps(l) for l in lines if not l["logger"].startswith("httpx"))
    check("server logs include requests but are non-empty", any(l["logger"] == "wanderly.request" for l in lines))
    check("password, bearer token and query string never appear in server logs",
          "pw-never-log-1" not in text and token not in text and "supersecretquery" not in text)

print("Startup log hides secrets")
secret_app, secret_settings, sbuf = build(
    **PROD, DATABASE_URL="postgresql://wanderly:s3cr3t-pw@db.example.com:5432/wanderly",
    ANTHROPIC_API_KEY="sk-ant-test-secret-key")
with TestClient(secret_app, raise_server_exceptions=False) as c:
    c.get("/health")
slines = log_lines(sbuf)
startup = [l for l in slines if l["message"] == "startup"]
check("startup logs the effective configuration", startup and startup[0]["config"]["app_env"] == "production")
check("DB password and API key are absent from all logs",
      "s3cr3t-pw" not in sbuf.getvalue() and "sk-ant-test-secret-key" not in sbuf.getvalue())
check("no SQLite-in-production warning for a PostgreSQL URL", not any("SQLite" in l["message"] for l in slines))
check("shutdown is logged", any(l["message"] == "shutdown" for l in slines))

# ---------------------------------------------------------------------- CORS
print("CORS (production)")
cors_app, _, _ = build(**PROD, CORS_ORIGINS="https://app.example.com")
with TestClient(cors_app, raise_server_exceptions=False) as c:
    ok = c.options("/api/posts", headers={"Origin": "https://app.example.com", "Access-Control-Request-Method": "POST",
                                          "Access-Control-Request-Headers": "authorization"})
    check("configured origin passes preflight", ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "https://app.example.com")
    check("credentials (cookies) are not enabled", "access-control-allow-credentials" not in ok.headers)
    no = c.options("/api/posts", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    check("unlisted origin is refused", "access-control-allow-origin" not in no.headers)
    r = c.get("/api/categories", headers={"Origin": "https://app.example.com"})
    check("simple request gets the CORS header and exposes the request id",
          r.headers["access-control-allow-origin"] == "https://app.example.com"
          and "x-request-id" in r.headers.get("access-control-expose-headers", "").lower())
    r = c.get("/boom", headers={"Origin": "https://app.example.com"})
    check("even a generic 500 carries CORS headers", r.status_code == 500 and r.headers.get("access-control-allow-origin") == "https://app.example.com")
with TestClient(prod_app, raise_server_exceptions=False) as c:
    r = c.get("/api/categories", headers={"Origin": "http://localhost:8000"})
    check("production without CORS_ORIGINS sends no CORS headers", "access-control-allow-origin" not in r.headers)

# ---------------------------------------------------------------- readiness
print("Readiness failure modes")
real_engine = database.engine
try:
    database.engine = database.create_db_engine(load_settings(
        {"WANDERLY_ENV_FILE": "", "DATABASE_URL": "sqlite:////nonexistent_dir_abc/x.db"}))
    with TestClient(prod_app, raise_server_exceptions=False) as c:
        r = c.get("/ready")
        check("unreachable database -> 503 not_ready",
              r.status_code == 503 and r.json() == {"status": "not_ready", "checks": {"database": "unavailable", "schema": "unknown"}})
        check("/ready failure leaks no path or driver message", "nonexistent_dir_abc" not in r.text and "unable to open" not in r.text)
        check("/health stays green while the database is down", c.get("/health").status_code == 200)

    database.engine = database.create_db_engine(load_settings(
        {"WANDERLY_ENV_FILE": "", "DATABASE_URL": "sqlite:///" + os.path.join(TMP, "empty.db").replace("\\", "/")}))
    with TestClient(prod_app, raise_server_exceptions=False) as c:
        r = c.get("/ready")
        check("reachable but unmigrated database -> 503 schema missing",
              r.status_code == 503 and r.json()["checks"] == {"database": "ok", "schema": "missing"})
finally:
    database.engine.dispose()
    database.engine = real_engine
with TestClient(prod_app, raise_server_exceptions=False) as c:
    check("readiness recovers once the database is back", c.get("/ready").status_code == 200)

# ------------------------------------------------------------ startup lifecycle
print("Startup / shutdown behaviour")
calls = {"init": 0, "seed": 0, "dispose": 0}
saved = (db.init_db, main_module.seed_if_empty, database.dispose_engine, db.purge_expired_sessions)


def stubs():
    for k in calls:
        calls[k] = 0
    db.init_db = lambda: calls.__setitem__("init", calls["init"] + 1)
    main_module.seed_if_empty = lambda: calls.__setitem__("seed", calls["seed"] + 1)
    database.dispose_engine = lambda: calls.__setitem__("dispose", calls["dispose"] + 1)


try:
    stubs()
    a, _, _ = build(APP_ENV="development")
    with TestClient(a):
        pass
    check("development creates tables, seeds, and disposes the engine on shutdown", calls == {"init": 1, "seed": 1, "dispose": 1})

    stubs()
    a, _, _ = build(APP_ENV="development", WANDERLY_SEED_DEMO="false")
    with TestClient(a):
        pass
    check("WANDERLY_SEED_DEMO=false disables seeding", calls["seed"] == 0 and calls["init"] == 1)

    stubs()
    a, _, pbuf = build(**PROD)
    with TestClient(a):
        pass
    check("production never auto-creates tables or seeds demo users", calls == {"init": 0, "seed": 0, "dispose": 1})

    stubs()
    a, _, _ = build(**PROD, DB_AUTO_CREATE="true")
    with TestClient(a):
        pass
    check("DB_AUTO_CREATE=true is honoured explicitly", calls["init"] == 1)

    stubs()
    db.purge_expired_sessions = lambda: (_ for _ in ()).throw(OperationalError("DELETE", {}, Exception("no such table")))
    a, _, qbuf = build(**PROD)
    with TestClient(a) as c:
        started = c.get("/health").status_code == 200
    check("an unmigrated database does not crash startup (readiness reports it)",
          started and any(l["message"] == "session_purge_skipped" for l in log_lines(qbuf)))
finally:
    db.init_db, main_module.seed_if_empty, database.dispose_engine, db.purge_expired_sessions = saved

# ------------------------------------------------------------ session settings
print("Session lifecycle")
uid = db.get_user_by_name("aarav")["id"]
tok = db.create_session(uid)
with database.SessionLocal() as s:
    row = s.get(LoginSession, tok)
    ttl = (row.expires_at - row.created_at).total_seconds()
check("new sessions use SESSION_TTL_SECONDS from settings", abs(ttl - 2_592_000) < 5)

now = datetime.now(timezone.utc)
with database.SessionLocal() as s:
    s.add(LoginSession(token="expired-token", user_id=uid, created_at=now - timedelta(days=40), expires_at=now - timedelta(days=10)))
    s.commit()
check("expired token is rejected", db.user_for_token("expired-token") is None)
removed = db.purge_expired_sessions()
check("purge removes expired sessions only", removed >= 1 and db.user_for_token(tok)["username"] == "aarav")
with database.SessionLocal() as s:
    check("expired row is really gone", s.get(LoginSession, "expired-token") is None)

gen = database.get_db()
session = next(gen)
check("get_db yields a usable session", session.execute(__import__("sqlalchemy").text("SELECT 1")).scalar() == 1)
try:
    gen.throw(RuntimeError("handler failed"))
except RuntimeError:
    pass
check("get_db rolls back and closes the session on error", session.in_transaction() is False)

print(f"\nALL {passed} HEALTH/HARDENING CHECKS PASSED")
