"""Production-hardening pieces: request middleware, error handlers, health checks, CORS.

Kept in one small module on purpose; ``main.create_app`` wires it together.
"""
from __future__ import annotations

import logging
import re
import time
import traceback
import uuid


from fastapi import APIRouter, FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError
from starlette.datastructures import Headers, MutableHeaders

from . import database
from .config import Settings
from .logging_config import request_id_var

log = logging.getLogger("wanderly.app")
access_log = logging.getLogger("wanderly.request")

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_QUIET_PATHS = {"/health", "/ready"}
_NO_STORE_PREFIXES = ("/api/", "/health", "/ready")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}
HSTS_VALUE = "max-age=31536000"


# --------------------------------------------------------------------- responses
def internal_error_body(settings: Settings, request_id: str, exc: BaseException) -> dict:
    """Body for a 500. Details appear only in development; never in production/test."""
    body = {"detail": "Internal server error", "request_id": request_id}
    if settings.expose_error_details:
        body["debug"] = {
            "type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exception(type(exc), exc, exc.__traceback__),
        }
    return body


# ---------------------------------------------------------------------- middleware
class RequestContextMiddleware:
    """Request id, structured access log, security headers and a last-resort 500 handler.

    Written as plain ASGI so that an unexpected exception can be logged with its
    traceback and turned into a generic JSON 500 (no stack trace for the client).
    """

    def __init__(self, app, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
        request_id = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        path = scope.get("path", "")
        started = time.perf_counter()
        state = {"status": 500, "started": False}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
                state["started"] = True
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if self.settings.is_production:
                    headers.setdefault("Strict-Transport-Security", HSTS_VALUE)
                if path.startswith(_NO_STORE_PREFIXES):
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception as exc:  # noqa: BLE001 - deliberate catch-all
                log.error(
                    "unhandled_exception",
                    exc_info=True,
                    extra={"method": scope.get("method"), "path": path},
                )
                if state["started"]:
                    raise
                response = JSONResponse(
                    internal_error_body(self.settings, request_id, exc), status_code=500
                )
                await response(scope, receive, send_wrapper)
        finally:
            status = state["status"]
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            if status >= 500:
                level = logging.ERROR
            elif path in _QUIET_PATHS and status < 400:
                level = logging.DEBUG
            else:
                level = logging.INFO
            # Path only: query strings, bodies and Authorization headers are never logged.
            access_log.log(
                level,
                "request",
                extra={"method": scope.get("method"), "path": path, "status": status, "duration_ms": duration_ms},
            )
            request_id_var.reset(token)


# ----------------------------------------------------------------- error handlers
def install_exception_handlers(app: FastAPI, settings: Settings) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if settings.is_development:
            return await request_validation_exception_handler(request, exc)
        # Same {"detail": [{type, loc, msg}, ...]} shape, minus the echoed input/ctx values.
        detail = [
            {"type": e.get("type"), "loc": list(e.get("loc", ())), "msg": e.get("msg")}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(OperationalError)
    async def database_unavailable(request: Request, exc: OperationalError):
        log.error("database_operational_error", exc_info=True, extra={"path": request.url.path})
        return JSONResponse(
            {"detail": "Service temporarily unavailable", "request_id": request_id_var.get()},
            status_code=503,
        )


# -------------------------------------------------------------------------- CORS
def install_cors(app: FastAPI, settings: Settings) -> None:
    """Enable CORS only when origins are configured (same-origin needs none).

    Authentication uses an Authorization header, not cookies, so credentials stay off.
    """
    if not settings.cors_origins:
        return
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
        expose_headers=[REQUEST_ID_HEADER],
        max_age=600,
    )


# ------------------------------------------------------------------------ health
def check_readiness(engine=None) -> dict:
    """Return ``{"database": ..., "schema": ...}``. Never raises, never leaks details."""
    engine = engine if engine is not None else database.engine
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        log.warning("readiness_database_check_failed", extra={"error_type": type(exc).__name__})
        return {"database": "unavailable", "schema": "unknown"}
    try:
        present = set(inspect(engine).get_table_names())
        missing = sorted(set(database.Base.metadata.tables) - present)
    except Exception as exc:  # noqa: BLE001
        log.warning("readiness_schema_check_failed", extra={"error_type": type(exc).__name__})
        return {"database": "ok", "schema": "unknown"}
    if missing:
        log.warning("readiness_schema_missing", extra={"missing_tables": missing})
        return {"database": "ok", "schema": "missing"}
    return {"database": "ok", "schema": "ok"}


def health_router() -> APIRouter:
    router = APIRouter(tags=["ops"])

    @router.api_route("/health", methods=["GET", "HEAD"])
    def health():
        """Liveness: the process is up. Touches nothing else."""
        return {"status": "ok"}

    @router.api_route("/ready", methods=["GET", "HEAD"])
    def ready():
        """Readiness: the database answers and the schema is in place."""
        checks = check_readiness()
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse(
            {"status": "ready" if ok else "not_ready", "checks": checks},
            status_code=200 if ok else 503,
        )

    return router
