"""SQLAlchemy data-access layer. Keeps the legacy db.py available for rollback."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import exists, false, func, or_, select, delete
from sqlalchemy.exc import IntegrityError

from .config import get_settings
from .database import Base, SessionLocal, engine
from .models import User, Session as LoginSession, Post, Like, Comment, Listing
from .security import hash_password, new_token


def init_db():
    """Create missing tables for local/test environments.

    Production deployments should apply Alembic migrations before starting.
    create_all does not alter existing tables.
    """
    Base.metadata.create_all(bind=engine)


def _dict(obj):
    return {column.name: getattr(obj, column.name) for column in obj.__table__.columns}


def _user_dict(user):
    return {"id": user.id, "username": user.username, "bio": user.bio}


def norm_dest(name: str) -> str:
    return " ".join(name.strip().split()).title()


def clean_tags(tags, limit=6, max_len=24):
    """Lowercase, trim, drop empties/duplicates, cap length and count."""
    out = []
    for tag in tags:
        tag = " ".join(str(tag).strip().lower().split())[:max_len].strip()
        if tag and "," not in tag and tag not in out:
            out.append(tag)
    return out[:limit]


# ---------- users / sessions ----------
def create_user(username, password, bio=""):
    with SessionLocal() as session:
        user = User(username=username, password_hash=hash_password(password), bio=bio)
        session.add(user)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise
        session.refresh(user)
        return user.id


def get_user_by_name(username):
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.username == username))
        return _dict(user) if user else None


def create_session(user_id):
    ttl_seconds = get_settings().session_ttl_seconds  # validated at startup
    token = new_token()
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        session.add(LoginSession(
            token=token,
            user_id=user_id,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        ))
        session.commit()
    return token


def user_for_token(token):
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        row = session.execute(
            select(User.id, User.username, User.bio)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(LoginSession.token == token, LoginSession.expires_at > now)
        ).first()
        return dict(row._mapping) if row else None


def purge_expired_sessions():
    """Delete sessions past their expiry; returns how many were removed."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        result = session.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
        session.commit()
        return result.rowcount or 0


def delete_session(token):
    with SessionLocal() as session:
        session.execute(delete(LoginSession).where(LoginSession.token == token))
        session.commit()


# ---------- posts ----------
def _post_select(viewer_id=0):
    """One SELECT that returns each post with its author, counts and liked-by-viewer flag.

    Counts are correlated scalar subqueries, so a whole feed costs one query
    instead of several per post.
    """
    likes = (
        select(func.count()).select_from(Like)
        .where(Like.post_id == Post.id).correlate(Post).scalar_subquery()
    )
    comments = (
        select(func.count()).select_from(Comment)
        .where(Comment.post_id == Post.id).correlate(Post).scalar_subquery()
    )
    if viewer_id:
        liked = exists().where(Like.post_id == Post.id, Like.user_id == viewer_id).correlate(Post)
    else:
        liked = false()
    return (
        select(
            Post,
            User.username.label("username"),
            likes.label("like_count"),
            comments.label("comment_count"),
            liked.label("liked_by_me"),
        )
        .join(User, User.id == Post.user_id)
    )


def _row_payload(row):
    post = row[0]
    data = _dict(post)
    # The schema fills updated_at at insert time; the API (and UI) treat it as
    # "null until edited", as the legacy layer did.
    if data["updated_at"] == data["created_at"]:
        data["updated_at"] = None
    data["tags"] = [tag for tag in (post.tags or "").split(",") if tag]
    data["username"] = row.username
    data["like_count"] = int(row.like_count or 0)
    data["comment_count"] = int(row.comment_count or 0)
    data["liked_by_me"] = bool(row.liked_by_me)
    return data


def create_post(user_id, title, body, destination, category, tags):
    with SessionLocal() as session:
        post = Post(
            user_id=user_id, title=title.strip(), body=body.strip(),
            destination=norm_dest(destination), category=category, tags=",".join(tags),
        )
        session.add(post)
        session.commit()
        session.refresh(post)
        return post.id


def list_posts(destination="", category="", q="", viewer_id=0, limit=100):
    with SessionLocal() as session:
        stmt = _post_select(viewer_id)
        if destination:
            stmt = stmt.where(func.lower(Post.destination) == destination.lower())
        if category:
            stmt = stmt.where(Post.category == category)
        if q:
            # Escape SQL LIKE metacharacters exactly as the SQLite implementation did.
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            stmt = stmt.where(or_(
                Post.title.ilike(pattern, escape="\\"),
                Post.body.ilike(pattern, escape="\\"),
                Post.tags.ilike(pattern, escape="\\"),
            ))
        stmt = stmt.order_by(Post.id.desc()).limit(limit)
        return [_row_payload(row) for row in session.execute(stmt).all()]


def post_exists(post_id):
    with SessionLocal() as session:
        return session.scalar(select(Post.id).where(Post.id == post_id)) is not None


def get_post(post_id, viewer_id=0):
    with SessionLocal() as session:
        row = session.execute(_post_select(viewer_id).where(Post.id == post_id)).first()
        return _row_payload(row) if row else None


def update_post(post_id, title, body, destination, category, tags):
    with SessionLocal() as session:
        post = session.get(Post, post_id)
        if post is None:
            return
        post.title = title.strip()
        post.body = body.strip()
        post.destination = norm_dest(destination)
        post.category = category
        post.tags = ",".join(tags)
        post.updated_at = datetime.now(timezone.utc)
        session.commit()


def delete_post(post_id):
    """Remove a post together with its likes and comments."""
    with SessionLocal() as session:
        session.execute(delete(Like).where(Like.post_id == post_id))
        session.execute(delete(Comment).where(Comment.post_id == post_id))
        session.execute(delete(Post).where(Post.id == post_id))
        session.commit()


def get_comment(comment_id):
    with SessionLocal() as session:
        comment = session.get(Comment, comment_id)
        return _dict(comment) if comment else None


def delete_comment(comment_id):
    with SessionLocal() as session:
        session.execute(delete(Comment).where(Comment.id == comment_id))
        session.commit()


def toggle_like(user_id, post_id):
    """Like or unlike. Safe against double-clicks: a concurrent duplicate insert is
    absorbed instead of surfacing as a 500."""
    with SessionLocal() as session:
        removed = session.execute(
            delete(Like).where(Like.user_id == user_id, Like.post_id == post_id)
        ).rowcount
        if removed:
            liked = False
        else:
            try:
                session.add(Like(user_id=user_id, post_id=post_id))
                session.flush()
                liked = True
            except IntegrityError:
                # Another request inserted the same like first (or the post vanished).
                session.rollback()
                liked = session.get(Like, (user_id, post_id)) is not None
        count = session.scalar(select(func.count()).select_from(Like).where(Like.post_id == post_id)) or 0
        session.commit()
        return {"liked": liked, "likes": count}


def add_comment(user_id, post_id, body):
    with SessionLocal() as session:
        session.add(Comment(post_id=post_id, user_id=user_id, body=body.strip()))
        session.commit()


def list_comments(post_id):
    with SessionLocal() as session:
        rows = session.execute(
            select(Comment.id, Comment.body, Comment.created_at, Comment.user_id, User.username)
            .join(User, User.id == Comment.user_id)
            .where(Comment.post_id == post_id)
            .order_by(Comment.id)
        ).all()
        return [dict(row._mapping) for row in rows]


def list_destinations():
    with SessionLocal() as session:
        rows = session.execute(
            select(Post.destination, func.count(Post.id).label("posts"))
            .group_by(Post.destination)
            .order_by(func.count(Post.id).desc(), Post.destination)
        ).all()
        return [dict(row._mapping) for row in rows]


def list_listings(destination=""):
    with SessionLocal() as session:
        stmt = select(Listing)
        if destination:
            stmt = stmt.where(func.lower(Listing.destination) == destination.lower())
        stmt = stmt.order_by(Listing.sponsored.desc(), Listing.id)
        return [_dict(row) for row in session.scalars(stmt).all()]
