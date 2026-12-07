"""SQLAlchemy engine, session factory and lifecycle helpers.

Lifecycle summary:
* One ``Engine`` (and its connection pool) per process, created at import from
  ``config.get_settings()`` and disposed on application shutdown.
* Sessions are short-lived: ``sql_db`` opens one per operation with
  ``with SessionLocal() as session`` (always closed, uncommitted work rolled back);
  ``get_db`` offers the same guarantee as a FastAPI dependency.
* ``pool_pre_ping`` discards connections the server has dropped.
"""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import StaticPool

from .config import Settings, get_settings, is_sqlite

_settings = get_settings()

# Kept for backwards compatibility with code that imported it from here.
DATABASE_URL = _settings.database_url


def engine_kwargs(settings: Settings) -> dict:
    """Driver/pool keyword arguments for ``create_engine`` (pure; easy to test)."""
    kwargs: dict = {"pool_pre_ping": True, "echo": settings.db_echo}
    url = settings.database_url
    if is_sqlite(url):
        # check_same_thread=False: FastAPI runs sync endpoints in a thread pool.
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
        if url in ("sqlite://", "sqlite:///:memory:") or ":memory:" in url:
            kwargs["poolclass"] = StaticPool  # one shared connection keeps the in-memory DB alive
    else:
        kwargs.update(
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout,
            pool_recycle=settings.db_pool_recycle,
            connect_args={"connect_timeout": settings.db_connect_timeout},
        )
    return kwargs


def create_db_engine(settings: Settings | None = None) -> Engine:
    settings = settings or get_settings()
    new_engine = create_engine(settings.database_url, **engine_kwargs(settings))
    if is_sqlite(settings.database_url):
        # SQLite ignores foreign keys unless enabled per connection (legacy db.py did this too).
        @event.listens_for(new_engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return new_engine


engine = create_db_engine(_settings)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI-compatible database session dependency."""
    session = SessionLocal()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engine() -> None:
    """Close every pooled connection (called on application shutdown)."""
    engine.dispose()
