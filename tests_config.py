"""Configuration tests (no web server needed). Run from the project root:  python tests_config.py
Uses temporary files only; your .env and real databases are never read or touched."""
import os
import re
import sqlite3
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
TMP = Path(tempfile.mkdtemp())
os.environ["DATABASE_URL"] = "sqlite:///" + (TMP / "config_test.db").as_posix()
os.environ["WANDERLY_ENV_FILE"] = ""          # never read a developer's .env during tests
os.environ["WANDERLY_DB"] = str(TMP / "legacy.db")
os.environ["LOG_LEVEL"] = "WARNING"
os.environ.pop("ANTHROPIC_API_KEY", None)

from backend import config as cfg  # noqa: E402
from backend.config import ConfigError, load_settings, parse_env_file  # noqa: E402

ROOT = Path(__file__).resolve().parent
passed = 0


def check(name, cond):
    global passed
    assert cond, f"FAILED: {name}"
    passed += 1
    print(f"  ok  {name}")


def env(**kw):
    """An isolated environment: no .env file, nothing inherited from os.environ."""
    return {"WANDERLY_ENV_FILE": "", **{k: str(v) for k, v in kw.items()}}


def errors_of(**kw):
    try:
        load_settings(env(**kw))
    except ConfigError as exc:
        return str(exc)
    return None


PG = "postgresql://wanderly:s3cr3t-pw@db.example.com:5432/wanderly"
PROD = dict(APP_ENV="production", DATABASE_URL=PG)

print("Defaults and environments")
d = load_settings(env())
check("default environment is development", d.app_env == "development" and d.is_development)
check("default DB is the SQLite file", d.database_url.startswith("sqlite:///") and d.database_url.endswith("wanderly_sqlalchemy.db"))
check("dev defaults: seed on, docs on, text logs, auto-create", d.seed_demo and d.enable_docs and d.log_format == "text" and d.db_auto_create)
check("dev default CORS is localhost only", d.cors_origins == ("http://localhost:8000", "http://127.0.0.1:8000"))
check("default session TTL is 30 days", d.session_ttl_seconds == 2_592_000)
check("aliases: prod / dev / testing", load_settings(env(APP_ENV="prod", DATABASE_URL=PG)).is_production
      and load_settings(env(APP_ENV="DEV")).is_development and load_settings(env(APP_ENV="testing")).app_env == "test")
t = load_settings(env(APP_ENV="test"))
check("test env does not seed unless asked", t.seed_demo is False)
p = load_settings(env(**PROD))
check("prod defaults: no seed, no docs, json logs, no auto-create, no CORS",
      not p.seed_demo and not p.enable_docs and p.log_format == "json" and not p.db_auto_create and p.cors_origins == ())
check("prod never exposes error details; dev does", not p.expose_error_details and d.expose_error_details)
check("unknown APP_ENV rejected", "APP_ENV" in (errors_of(APP_ENV="staging") or ""))

print("Database URL")
check("postgresql:// -> psycopg driver", p.database_url == "postgresql+psycopg://wanderly:s3cr3t-pw@db.example.com:5432/wanderly")
check("postgres:// -> psycopg driver", load_settings(env(APP_ENV="production", DATABASE_URL=PG.replace("postgresql", "postgres"))).database_url.startswith("postgresql+psycopg://"))
check("explicit +driver URL untouched", cfg.normalize_database_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db")
check("SQLite URL kept as given", load_settings(env(DATABASE_URL="sqlite:///./x.db")).database_url == "sqlite:///./x.db")
check("production requires DATABASE_URL", "DATABASE_URL is required" in (errors_of(APP_ENV="production") or ""))
check("unsupported scheme rejected", "DATABASE_URL" in (errors_of(DATABASE_URL="mysql://u:p@h/db") or ""))
check("production SQLite allowed but warned", any("SQLite" in w for w in load_settings(env(APP_ENV="production", DATABASE_URL="sqlite:///x.db")).warnings))
check("empty DATABASE_URL means 'not set'", load_settings(env(DATABASE_URL="")).database_url.endswith("wanderly_sqlalchemy.db"))

print("Secrets stay out of repr / logs")
secret_settings = load_settings(env(**PROD, ANTHROPIC_API_KEY="sk-ant-test-secret-key"))
blob = repr(secret_settings) + str(secret_settings.safe_summary()) + secret_settings.safe_database_url
check("DB password hidden everywhere", "s3cr3t-pw" not in blob and "***" in secret_settings.safe_database_url)
check("API key hidden everywhere", "sk-ant-test-secret-key" not in blob)
check("API key still available to the AI module", secret_settings.anthropic_api_key == "sk-ant-test-secret-key")
check("safe_summary reports ai_enabled only as a flag", secret_settings.safe_summary()["ai_enabled"] is True)

print("Production safety rules")
msg = errors_of(**PROD, CORS_ORIGINS="*", WANDERLY_SEED_DEMO="true", DB_ECHO="true")
check("production rejects '*' CORS", "'*'" in msg)
check("production rejects demo seeding", "WANDERLY_SEED_DEMO" in msg)
check("production rejects DB_ECHO", "DB_ECHO" in msg)
check("all problems are reported together", msg.count("\n  - ") == 3)
check("development allows '*' CORS", load_settings(env(CORS_ORIGINS="*")).cors_origins == ("*",))
check("explicit origins accepted, trailing slash and case normalised, deduplicated",
      load_settings(env(**PROD, CORS_ORIGINS="https://App.Example.com/, https://app.example.com ,http://localhost:5173")).cors_origins
      == ("https://app.example.com", "http://localhost:5173"))
check("origin with a path is rejected", "CORS_ORIGINS" in (errors_of(CORS_ORIGINS="https://a.example.com/app") or ""))
check("origin without scheme is rejected", "CORS_ORIGINS" in (errors_of(CORS_ORIGINS="app.example.com") or ""))
check("plain-http production origin is warned", any("plain http" in w for w in load_settings(env(**PROD, CORS_ORIGINS="http://app.example.com")).warnings))

print("Session / auth settings")
check("TTL 0 rejected", "SESSION_TTL_SECONDS" in (errors_of(SESSION_TTL_SECONDS="0") or ""))
check("TTL negative rejected", "SESSION_TTL_SECONDS" in (errors_of(SESSION_TTL_SECONDS="-5") or ""))
check("TTL non-numeric rejected", "integer" in (errors_of(SESSION_TTL_SECONDS="soon") or ""))
check("TTL above one year rejected", "SESSION_TTL_SECONDS" in (errors_of(SESSION_TTL_SECONDS=10**9) or ""))
check("TTL honoured", load_settings(env(SESSION_TTL_SECONDS="3600")).session_ttl_seconds == 3600)
check("bad boolean rejected", "true or false" in (errors_of(ENABLE_DOCS="maybe") or ""))
check("bad LOG_LEVEL rejected", "LOG_LEVEL" in (errors_of(LOG_LEVEL="loud") or ""))
check("bad LOG_FORMAT rejected", "LOG_FORMAT" in (errors_of(LOG_FORMAT="xml") or ""))
check("pool size bounds enforced", "DB_POOL_SIZE" in (errors_of(DB_POOL_SIZE="0") or ""))

print(".env file support")
envfile = TMP / "sample.env"
envfile.write_text(
    "# comment\n\nAPP_ENV=production\nexport DATABASE_URL=\"postgresql://u:pw@h/db\"\n"
    "LOG_LEVEL='debug'   \nSESSION_TTL_SECONDS=7200 # inline comment\nNOT A LINE\n1BAD=x\nCORS_ORIGINS=\n",
    encoding="utf-8",
)
parsed = parse_env_file(envfile)
check("parser handles comments, export, quotes, inline comments",
      parsed["APP_ENV"] == "production" and parsed["DATABASE_URL"] == "postgresql://u:pw@h/db"
      and parsed["LOG_LEVEL"] == "debug" and parsed["SESSION_TTL_SECONDS"] == "7200")
check("parser skips malformed lines", "NOT A LINE" not in parsed and "1BAD" not in parsed)
check("missing .env file is fine", parse_env_file(TMP / "nope.env") == {})
from_file = load_settings({"WANDERLY_ENV_FILE": str(envfile), "WANDERLY_SEED_DEMO": "false"})
check(".env values are used", from_file.is_production and from_file.session_ttl_seconds == 7200 and from_file.log_level == "DEBUG")
over = load_settings({"WANDERLY_ENV_FILE": str(envfile), "SESSION_TTL_SECONDS": "99999"})
check("real environment overrides .env", over.session_ttl_seconds == 99999)
check("WANDERLY_ENV_FILE='' disables .env loading", load_settings({"WANDERLY_ENV_FILE": ""}).is_development)
before = dict(os.environ)
load_settings({"WANDERLY_ENV_FILE": str(envfile)})
check(".env values are not copied into os.environ", dict(os.environ) == before)
example = load_settings({"WANDERLY_ENV_FILE": str(ROOT / ".env.example")})
check(".env.example loads cleanly as a development config", example.is_development and example.anthropic_api_key is None)

print("Engine configuration")
from backend import database  # noqa: E402

pg_kwargs = database.engine_kwargs(p)
check("PostgreSQL gets pool + timeout settings",
      pg_kwargs["pool_size"] == 5 and pg_kwargs["max_overflow"] == 10 and pg_kwargs["pool_pre_ping"] is True
      and pg_kwargs["connect_args"] == {"connect_timeout": 10})
sq_kwargs = database.engine_kwargs(d)
check("SQLite gets thread-safe connect args and no pool sizing",
      sq_kwargs["connect_args"]["check_same_thread"] is False and "pool_size" not in sq_kwargs)
check("in-memory SQLite uses a static pool", "poolclass" in database.engine_kwargs(load_settings(env(DATABASE_URL="sqlite://"))))
check("DB_ECHO is passed through", database.engine_kwargs(load_settings(env(DB_ECHO="true")))["echo"] is True)
eng = database.create_db_engine(load_settings(env(DATABASE_URL="sqlite:///" + (TMP / "fk.db").as_posix())))
with eng.connect() as c:
    fk = c.exec_driver_sql("PRAGMA foreign_keys").scalar()
check("SQLite engine enables foreign keys", fk == 1)
eng.dispose()
try:
    import psycopg  # noqa: F401
    pg_engine = database.create_db_engine(p)
    check("PostgreSQL engine builds (psycopg installed)", pg_engine.dialect.name == "postgresql")
    pg_engine.dispose()
except ModuleNotFoundError:
    print("  skip PostgreSQL engine build (psycopg not installed in this environment)")

print("Repository hygiene")
gi = (ROOT / ".gitignore").read_text().splitlines()
check(".gitignore ignores .env and .env.*", ".env" in gi and ".env.*" in gi)
check(".gitignore keeps .env.example tracked", "!.env.example" in gi)
check(".gitignore ignores SQLite files and venvs", "*.db" in gi and "venv/" in gi and "*.db-wal" in gi)
# USER:PASSWORD is the documented placeholder in .env.example, not a credential.
secret_patterns = [
    r"sk-ant-[A-Za-z0-9_-]{8,}",
    r"postgres(ql)?(\+\w+)?://(?!USER:PASSWORD@)[^\s:@/]+:[^\s@/]+@",
    r"AKIA[0-9A-Z]{16}",
]
scanned = list((ROOT / "backend").glob("*.py")) + [ROOT / ".env.example", ROOT / "alembic.ini"]
hits = [str(f.name) for f in scanned for pat in secret_patterns if re.search(pat, f.read_text(errors="ignore"))]
check("no hardcoded keys or credentialed URLs in source/config", hits == [])
example_text = (ROOT / ".env.example").read_text()
check(".env.example holds no values for secrets", re.search(r"^ANTHROPIC_API_KEY=\s*$", example_text, re.M) is not None)

print("Rollback path (legacy SQLite layer)")
from backend import db as legacy  # noqa: E402

legacy.init_db()
uid = legacy.create_user("legacyuser", "secret1", "bio")
check("legacy db.py still imports and works on its own", legacy.get_user_by_name("legacyuser")["id"] == uid)
check("legacy module is independent of the new settings", legacy.DB_PATH == str(TMP / "legacy.db"))
check("legacy rollback artifacts still shipped", (ROOT / "backend" / "db.py").exists())

print(f"\nALL {passed} CONFIG CHECKS PASSED")
