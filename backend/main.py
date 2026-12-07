"""Wanderly API. Run from the project root:  uvicorn backend.main:app --reload

Configuration comes from backend/config.py (environment variables / local .env).
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import List, Optional

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from sqlalchemy.exc import IntegrityError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import ai, database, sql_db as db
from .config import Settings, get_settings
from .hardening import (
    RequestContextMiddleware,
    health_router,
    install_cors,
    install_exception_handlers,
)
from .logging_config import configure_logging
from .ratelimit import RateLimiter, client_ip, enforce
from .security import verify_password
from .seed import seed_if_empty

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")

log = logging.getLogger("wanderly.app")

router = APIRouter()

# Per-process limits (see ratelimit.py). Generous for humans, tight enough to stop cost abuse.
auth_limiter = RateLimiter(limit=20, window_seconds=60)      # per IP: signup + login attempts
tags_limiter = RateLimiter(limit=20, window_seconds=60)      # per user: AI tag suggestions
summary_limiter = RateLimiter(limit=40, window_seconds=60)   # per IP: destination summaries


# ---------- auth helpers ----------
def optional_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return db.user_for_token(authorization.split(" ", 1)[1].strip())


def required_user(user=Depends(optional_user)):
    if user is None:
        raise HTTPException(status_code=401, detail="Please log in first")
    return user


# ---------- request models ----------
class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=30, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=6, max_length=100)
    bio: str = Field(default="", max_length=200)


class PostIn(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    body: str = Field(min_length=10, max_length=4000)
    destination: str = Field(min_length=2, max_length=60)
    category: str
    tags: List[str] = Field(default_factory=list)


    @field_validator("title", "body", "destination")
    @classmethod
    def not_blank(cls, v: str):
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=1000)

    @field_validator("body")
    @classmethod
    def not_blank(cls, v: str):
        if not v.strip():
            raise ValueError("must not be blank")
        return v


class TagRequest(BaseModel):
    title: str = ""
    body: str = Field(min_length=10)
    destination: str = ""


# ---------- auth ----------
@router.post("/api/signup")
def signup(c: Credentials, request: Request):
    enforce(auth_limiter, "auth:" + client_ip(request))
    try:
        uid = db.create_user(c.username, c.password, c.bio)
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Username already taken")
    return {"token": db.create_session(uid), "user": {"id": uid, "username": c.username}}


@router.post("/api/login")
def login(c: Credentials, request: Request):
    enforce(auth_limiter, "auth:" + client_ip(request))
    row = db.get_user_by_name(c.username)
    if row is None or not verify_password(c.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Wrong username or password")
    return {"token": db.create_session(row["id"]), "user": {"id": row["id"], "username": row["username"]}}


@router.post("/api/logout")
def logout(authorization: Optional[str] = Header(None)):
    if authorization and authorization.lower().startswith("bearer "):
        db.delete_session(authorization.split(" ", 1)[1].strip())
    return {"ok": True}


@router.get("/api/me")
def me(user=Depends(required_user)):
    return dict(user)


# ---------- posts ----------
@router.get("/api/categories")
def categories():
    return ai.CATEGORIES


@router.get("/api/destinations")
def destinations():
    return db.list_destinations()


@router.get("/api/posts")
def posts(destination: str = "", category: str = "", q: str = "", user=Depends(optional_user)):
    return db.list_posts(destination.strip(), category, q.strip(), user["id"] if user else 0)


@router.post("/api/posts")
def create_post(p: PostIn, user=Depends(required_user)):
    if p.category not in ai.CATEGORIES:
        raise HTTPException(status_code=422, detail="Unknown category")
    pid = db.create_post(user["id"], p.title, p.body, p.destination, p.category, db.clean_tags(p.tags))
    return {"id": pid}


def _own_post_or_error(post_id: int, user):
    post = db.get_post(post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    if post["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only change your own posts")
    return post


@router.get("/api/posts/{post_id}")
def get_post(post_id: int, user=Depends(optional_user)):
    post = db.get_post(post_id, user["id"] if user else 0)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    return post


@router.put("/api/posts/{post_id}")
def edit_post(post_id: int, p: PostIn, user=Depends(required_user)):
    _own_post_or_error(post_id, user)
    if p.category not in ai.CATEGORIES:
        raise HTTPException(status_code=422, detail="Unknown category")
    db.update_post(post_id, p.title, p.body, p.destination, p.category, db.clean_tags(p.tags))
    return db.get_post(post_id, user["id"])


@router.delete("/api/posts/{post_id}")
def remove_post(post_id: int, user=Depends(required_user)):
    _own_post_or_error(post_id, user)
    db.delete_post(post_id)
    return {"deleted": post_id}


@router.post("/api/posts/{post_id}/like")
def like(post_id: int, user=Depends(required_user)):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    return db.toggle_like(user["id"], post_id)


@router.get("/api/posts/{post_id}/comments")
def get_comments(post_id: int):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    return db.list_comments(post_id)


@router.post("/api/posts/{post_id}/comments")
def post_comment(post_id: int, c: CommentIn, user=Depends(required_user)):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    db.add_comment(user["id"], post_id, c.body)
    return db.list_comments(post_id)


@router.delete("/api/comments/{comment_id}")
def remove_comment(comment_id: int, user=Depends(required_user)):
    row = db.get_comment(comment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only delete your own comments")
    db.delete_comment(comment_id)
    return {"deleted": comment_id}


# ---------- AI ----------
@router.post("/api/ai/suggest-tags")
def suggest_tags(t: TagRequest, user=Depends(required_user)):
    enforce(tags_limiter, f"tags:{user['id']}")
    return ai.suggest_tags(t.title, t.body, t.destination)


@router.get("/api/destinations/{name}/summary")
def destination_summary(name: str, request: Request):
    enforce(summary_limiter, "summary:" + client_ip(request))
    destination = db.norm_dest(name)
    return ai.summarize_destination(destination, db.list_posts(destination=destination))


# ---------- commercial layer ----------
@router.get("/api/listings")
def listings(destination: str = ""):
    return db.list_listings(destination.strip())


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    """Build the application. ``settings`` defaults to the process-wide configuration."""
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("startup", extra={"config": settings.safe_summary()})
        for warning in settings.warnings:
            log.warning(warning)

        if settings.db_auto_create:
            db.init_db()
        else:
            log.info("DB_AUTO_CREATE is off; expecting the schema to be migrated (alembic upgrade head)")

        try:
            purged = db.purge_expired_sessions()
            if purged:
                log.info("expired_sessions_purged", extra={"count": purged})
        except Exception as exc:  # noqa: BLE001 - e.g. schema not migrated yet; /ready reports it
            log.warning("session_purge_skipped", extra={"error_type": type(exc).__name__})

        if settings.seed_demo and not settings.is_production:
            seed_if_empty()

        yield

        database.dispose_engine()
        log.info("shutdown")

    docs = settings.enable_docs
    app = FastAPI(
        title="Wanderly",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )

    # Middleware order: the last one added is outermost. CORS wraps the request
    # middleware so that even generic 500 responses carry CORS headers.
    app.add_middleware(RequestContextMiddleware, settings=settings)
    install_cors(app, settings)
    install_exception_handlers(app, settings)

    app.include_router(health_router())
    app.include_router(router)

    @app.get("/api/meta")
    def meta():
        """Tiny public hints for the UI. The demo-login note is shown only where demo data is seeded."""
        return {"demo_login": bool(settings.seed_demo and not settings.is_production)}

    # ---------- frontend ----------
    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

    @app.get("/")
    def index():
        return FileResponse(os.path.join(FRONTEND, "index.html"))

    return app


app = create_app()
