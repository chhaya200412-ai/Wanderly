"""Centralised, environment-driven configuration for Wanderly.

Every setting the backend reads comes from here. Precedence (highest first):

    1. real process environment variables
    2. a local ``.env`` file in the project root (development convenience; never committed)
    3. built-in defaults

The ``.env`` file is parsed by a tiny built-in reader and is *not* copied into
``os.environ``, so values never leak into child processes. Set
``WANDERLY_ENV_FILE`` to use a different file, or to an empty string to disable
``.env`` loading entirely (the test scripts do this).

Invalid configuration raises ``ConfigError`` at startup listing every problem,
rather than failing later on the first request.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_SQLITE_PATH = BACKEND_DIR / "wanderly_sqlalchemy.db"

ENVIRONMENTS = ("development", "test", "production")
_ENV_ALIASES = {"dev": "development", "prod": "production", "testing": "test"}
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("json", "text")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

MAX_SESSION_TTL_SECONDS = 365 * 24 * 3600


class ConfigError(RuntimeError):
    """Raised when the environment holds missing or invalid configuration."""


# --------------------------------------------------------------------------- .env
def parse_env_file(path: Path) -> dict:
    """Parse simple ``KEY=VALUE`` lines. Supports comments, ``export`` and quotes."""
    values: dict = {}
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


def _merged_environment(environ: Optional[Mapping[str, str]]) -> dict:
    """Real environment wins over the .env file."""
    environ = os.environ if environ is None else environ
    merged: dict = {}
    env_file = environ.get("WANDERLY_ENV_FILE")
    if env_file is None:
        env_file = str(PROJECT_ROOT / ".env")
    if env_file.strip():
        merged.update(parse_env_file(Path(env_file)))
    merged.update(environ)
    return merged


# ----------------------------------------------------------------------- helpers
def normalize_database_url(url: str) -> str:
    """Map common PostgreSQL URL spellings onto the psycopg 3 driver."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def redact_database_url(url: str) -> str:
    """Return the URL with any password masked (safe for logs and /repr)."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:
        return "<unparseable database url>"


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def _parse_origin(origin: str) -> Optional[str]:
    """Return a normalised ``scheme://host[:port]`` origin, or None if invalid."""
    origin = origin.strip().rstrip("/")
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.path or parts.query or parts.fragment or parts.username or parts.password:
        return None
    return origin.lower()


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


# ---------------------------------------------------------------------- settings
@dataclass(frozen=True)
class Settings:
    app_env: str
    database_url: str = field(repr=False)
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout: int
    db_pool_recycle: int
    db_connect_timeout: int
    db_echo: bool
    db_auto_create: bool
    cors_origins: Tuple[str, ...]
    session_ttl_seconds: int
    seed_demo: bool
    enable_docs: bool
    log_level: str
    log_format: str
    anthropic_api_key: Optional[str] = field(repr=False)
    ai_model: str
    warnings: Tuple[str, ...] = field(default=(), compare=False)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_development(self) -> bool:
        return self.app_env == "development"

    @property
    def safe_database_url(self) -> str:
        return redact_database_url(self.database_url)

    @property
    def database_backend(self) -> str:
        return "sqlite" if is_sqlite(self.database_url) else "postgresql"

    @property
    def expose_error_details(self) -> bool:
        """Only development may put exception details in HTTP responses."""
        return self.is_development

    def safe_summary(self) -> dict:
        """Loggable view of the configuration. Contains no secrets."""
        return {
            "app_env": self.app_env,
            "database": self.safe_database_url,
            "db_auto_create": self.db_auto_create,
            "cors_origins": list(self.cors_origins),
            "session_ttl_seconds": self.session_ttl_seconds,
            "seed_demo": self.seed_demo,
            "enable_docs": self.enable_docs,
            "log_level": self.log_level,
            "log_format": self.log_format,
            "ai_enabled": bool(self.anthropic_api_key),
            "ai_model": self.ai_model,
        }


def load_settings(environ: Optional[Mapping[str, str]] = None) -> Settings:
    """Build and validate ``Settings``. Pass ``environ`` to avoid touching os.environ."""
    env = _merged_environment(environ)
    errors: list = []
    warnings: list = []

    def get(name: str, default: Optional[str] = None) -> Optional[str]:
        value = env.get(name)
        if value is None or not str(value).strip():
            return default
        return str(value).strip()

    def get_int(name: str, default: int, minimum: int, maximum: int) -> int:
        raw = get(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError:
            errors.append(f"{name} must be an integer (got {raw!r})")
            return default
        if not minimum <= value <= maximum:
            errors.append(f"{name} must be between {minimum} and {maximum} (got {value})")
            return default
        return value

    def get_bool(name: str, default: bool) -> bool:
        raw = get(name)
        if raw is None:
            return default
        low = raw.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        errors.append(f"{name} must be true or false (got {raw!r})")
        return default

    # --- environment
    raw_env = (get("APP_ENV", "development") or "development").lower()
    app_env = _ENV_ALIASES.get(raw_env, raw_env)
    if app_env not in ENVIRONMENTS:
        errors.append(f"APP_ENV must be one of {', '.join(ENVIRONMENTS)} (got {raw_env!r})")
        app_env = "development"
    production = app_env == "production"

    # --- database
    raw_url = get("DATABASE_URL")
    if raw_url is None:
        if production:
            errors.append("DATABASE_URL is required when APP_ENV=production")
        raw_url = f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}"
    database_url = normalize_database_url(raw_url)
    if not (database_url.startswith("sqlite") or database_url.startswith("postgresql")):
        errors.append("DATABASE_URL must start with sqlite:// , postgresql:// or postgres://")
    else:
        try:
            make_url(database_url)
        except Exception:
            errors.append("DATABASE_URL is not a valid SQLAlchemy URL")
    if production and is_sqlite(database_url):
        warnings.append(
            "Production is using SQLite: it is single-writer and its file is lost on "
            "ephemeral disks. Use PostgreSQL for real deployments."
        )

    pool_size = get_int("DB_POOL_SIZE", 5, 1, 100)
    max_overflow = get_int("DB_MAX_OVERFLOW", 10, 0, 200)
    pool_timeout = get_int("DB_POOL_TIMEOUT", 30, 1, 600)
    pool_recycle = get_int("DB_POOL_RECYCLE", 1800, -1, 86400)
    connect_timeout = get_int("DB_CONNECT_TIMEOUT", 10, 1, 120)
    db_echo = get_bool("DB_ECHO", False)
    if production and db_echo:
        errors.append("DB_ECHO must be false in production (SQL logs can contain credentials and tokens)")
    db_auto_create = get_bool("DB_AUTO_CREATE", not production)

    # --- CORS
    cors: list = []
    raw_cors = get("CORS_ORIGINS", "")
    if raw_cors is None or raw_cors == "":
        if app_env != "production":
            raw_cors = "http://localhost:8000,http://127.0.0.1:8000"
    for item in (raw_cors or "").split(","):
        item = item.strip()
        if not item:
            continue
        if item == "*":
            if production:
                errors.append("CORS_ORIGINS must list explicit origins in production; '*' is not allowed")
            else:
                cors.append("*")
            continue
        origin = _parse_origin(item)
        if origin is None:
            errors.append(f"CORS_ORIGINS entry {item!r} is not a valid origin (use scheme://host[:port], no path)")
            continue
        host = urlsplit(origin).hostname or ""
        if production and origin.startswith("http://") and host not in _LOCAL_HOSTS:
            warnings.append(f"CORS origin {origin} is plain http in production")
        if origin not in cors:
            cors.append(origin)

    # --- sessions / auth
    ttl = get_int("SESSION_TTL_SECONDS", 2_592_000, 60, MAX_SESSION_TTL_SECONDS)

    # --- demo data
    seed_demo = get_bool("WANDERLY_SEED_DEMO", app_env == "development")
    if production and seed_demo:
        errors.append("WANDERLY_SEED_DEMO must be false in production (demo users share a known password)")

    # --- docs
    enable_docs = get_bool("ENABLE_DOCS", not production)

    # --- logging
    log_level = (get("LOG_LEVEL", "INFO") or "INFO").upper()
    if log_level not in LOG_LEVELS:
        errors.append(f"LOG_LEVEL must be one of {', '.join(LOG_LEVELS)} (got {log_level!r})")
        log_level = "INFO"
    log_format = (get("LOG_FORMAT", "json" if production else "text") or "text").lower()
    if log_format not in LOG_FORMATS:
        errors.append(f"LOG_FORMAT must be json or text (got {log_format!r})")
        log_format = "text"

    # --- AI
    api_key = get("ANTHROPIC_API_KEY")
    ai_model = get("AI_MODEL", "claude-haiku-5-5") or "claude-haiku-5-5"

    if errors:
        raise ConfigError(
            "Invalid Wanderly configuration:\n  - " + "\n  - ".join(errors)
        )

    return Settings(
        app_env=app_env,
        database_url=database_url,
        db_pool_size=pool_size,
        db_max_overflow=max_overflow,
        db_pool_timeout=pool_timeout,
        db_pool_recycle=pool_recycle,
        db_connect_timeout=connect_timeout,
        db_echo=db_echo,
        db_auto_create=db_auto_create,
        cors_origins=tuple(cors),
        session_ttl_seconds=ttl,
        seed_demo=seed_demo,
        enable_docs=enable_docs,
        log_level=log_level,
        log_format=log_format,
        anthropic_api_key=api_key,
        ai_model=ai_model,
        warnings=tuple(warnings),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, read once on first use."""
    return load_settings()


def reload_settings() -> Settings:
    """Re-read the environment (used by tests and tooling)."""
    get_settings.cache_clear()
    return get_settings()
