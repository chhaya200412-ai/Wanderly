"""Wanderly API. Run from the project root:  uvicorn backend.main:app --reload"""
import os
from contextlib import asynccontextmanager
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy.exc import IntegrityError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import ai, sql_db as db
from .security import verify_password
from .seed import seed_if_empty

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()

    environment = os.environ.get("APP_ENV", "development").lower()
    seed_demo = os.environ.get("WANDERLY_SEED_DEMO", "true").lower() in {"1", "true", "yes"}

    if environment == "development" and seed_demo:
        seed_if_empty()

    yield


app = FastAPI(title="Wanderly", lifespan=lifespan)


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
@app.post("/api/signup")
def signup(c: Credentials):
    try:
        uid = db.create_user(c.username, c.password, c.bio)
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Username already taken")
    return {"token": db.create_session(uid), "user": {"id": uid, "username": c.username}}


@app.post("/api/login")
def login(c: Credentials):
    row = db.get_user_by_name(c.username)
    if row is None or not verify_password(c.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Wrong username or password")
    return {"token": db.create_session(row["id"]), "user": {"id": row["id"], "username": row["username"]}}


@app.post("/api/logout")
def logout(authorization: Optional[str] = Header(None)):
    if authorization and authorization.lower().startswith("bearer "):
        db.delete_session(authorization.split(" ", 1)[1].strip())
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(required_user)):
    return dict(user)


# ---------- posts ----------
@app.get("/api/categories")
def categories():
    return ai.CATEGORIES


@app.get("/api/destinations")
def destinations():
    return db.list_destinations()


@app.get("/api/posts")
def posts(destination: str = "", category: str = "", q: str = "", user=Depends(optional_user)):
    return db.list_posts(destination.strip(), category, q.strip(), user["id"] if user else 0)


@app.post("/api/posts")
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


@app.get("/api/posts/{post_id}")
def get_post(post_id: int, user=Depends(optional_user)):
    post = db.get_post(post_id, user["id"] if user else 0)
    if post is None:
        raise HTTPException(status_code=404, detail="Post not found")
    return post


@app.put("/api/posts/{post_id}")
def edit_post(post_id: int, p: PostIn, user=Depends(required_user)):
    _own_post_or_error(post_id, user)
    if p.category not in ai.CATEGORIES:
        raise HTTPException(status_code=422, detail="Unknown category")
    db.update_post(post_id, p.title, p.body, p.destination, p.category, db.clean_tags(p.tags))
    return db.get_post(post_id, user["id"])


@app.delete("/api/posts/{post_id}")
def remove_post(post_id: int, user=Depends(required_user)):
    _own_post_or_error(post_id, user)
    db.delete_post(post_id)
    return {"deleted": post_id}


@app.post("/api/posts/{post_id}/like")
def like(post_id: int, user=Depends(required_user)):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    return db.toggle_like(user["id"], post_id)


@app.get("/api/posts/{post_id}/comments")
def get_comments(post_id: int):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    return db.list_comments(post_id)


@app.post("/api/posts/{post_id}/comments")
def post_comment(post_id: int, c: CommentIn, user=Depends(required_user)):
    if not db.post_exists(post_id):
        raise HTTPException(status_code=404, detail="Post not found")
    db.add_comment(user["id"], post_id, c.body)
    return db.list_comments(post_id)


@app.delete("/api/comments/{comment_id}")
def remove_comment(comment_id: int, user=Depends(required_user)):
    row = db.get_comment(comment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if row["user_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You can only delete your own comments")
    db.delete_comment(comment_id)
    return {"deleted": comment_id}


# ---------- AI ----------
@app.post("/api/ai/suggest-tags")
def suggest_tags(t: TagRequest, user=Depends(required_user)):
    return ai.suggest_tags(t.title, t.body, t.destination)


@app.get("/api/destinations/{name}/summary")
def destination_summary(name: str):
    destination = db.norm_dest(name)
    return ai.summarize_destination(destination, db.list_posts(destination=destination))


# ---------- commercial layer ----------
@app.get("/api/listings")
def listings(destination: str = ""):
    return db.list_listings(destination.strip())


# ---------- frontend ----------
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND, "index.html"))
