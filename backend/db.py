"""SQLite schema and data-access helpers."""
import os
import sqlite3
from contextlib import contextmanager

from .security import hash_password, new_token

DB_PATH = os.environ.get("WANDERLY_DB", os.path.join(os.path.dirname(__file__), "wanderly.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    bio TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    destination TEXT NOT NULL,
    category TEXT NOT NULL,
    tags TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS likes (
    user_id INTEGER NOT NULL REFERENCES users(id),
    post_id INTEGER NOT NULL REFERENCES posts(id),
    PRIMARY KEY (user_id, post_id)
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    destination TEXT NOT NULL,
    kind TEXT NOT NULL,            -- stay | tour | gear
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    price_text TEXT DEFAULT '',
    affiliate_url TEXT DEFAULT '#',
    sponsored INTEGER DEFAULT 0
);
"""


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)

        # Lightweight migrations for existing SQLite databases.
        post_cols = [r["name"] for r in c.execute("PRAGMA table_info(posts)")]
        if "updated_at" not in post_cols:
            c.execute("ALTER TABLE posts ADD COLUMN updated_at TEXT")

        session_cols = [r["name"] for r in c.execute("PRAGMA table_info(sessions)")]
        if "expires_at" not in session_cols:
            c.execute("ALTER TABLE sessions ADD COLUMN expires_at TEXT")

        # Expired legacy sessions are intentionally invalidated.
        c.execute("DELETE FROM sessions WHERE expires_at IS NULL")

        c.executescript("""
            CREATE INDEX IF NOT EXISTS idx_posts_destination ON posts(destination);
            CREATE INDEX IF NOT EXISTS idx_posts_category ON posts(category);
            CREATE INDEX IF NOT EXISTS idx_posts_created ON posts(created_at);
            CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
        """)


def norm_dest(name: str) -> str:
    return " ".join(name.strip().split()).title()


# ---------- users / sessions ----------
def create_user(username, password, bio=""):
    with conn() as c:
        cur = c.execute(
            "INSERT INTO users (username, password_hash, bio) VALUES (?,?,?)",
            (username, hash_password(password), bio),
        )
        return cur.lastrowid


def get_user_by_name(username):
    with conn() as c:
        return c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()


def create_session(user_id):
    token = new_token()
    ttl_seconds = int(os.environ.get("SESSION_TTL_SECONDS", "2592000"))
    if ttl_seconds <= 0:
        raise ValueError("SESSION_TTL_SECONDS must be positive")

    with conn() as c:
        c.execute(
            "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, datetime('now', ?))",
            (token, user_id, f"+{ttl_seconds} seconds"),
        )
    return token


def user_for_token(token):
    with conn() as c:
        return c.execute(
            """SELECT u.id, u.username, u.bio
               FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token=? AND s.expires_at > CURRENT_TIMESTAMP""",
            (token,),
        ).fetchone()


def delete_session(token):
    with conn() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (token,))


# ---------- posts ----------
def clean_tags(tags, limit=6, max_len=24):
    """Lowercase, trim, drop empties/duplicates, cap length and count."""
    out = []
    for t in tags:
        t = " ".join(str(t).strip().lower().split())[:max_len].strip()
        if t and "," not in t and t not in out:
            out.append(t)
    return out[:limit]


def create_post(user_id, title, body, destination, category, tags):
    with conn() as c:
        cur = c.execute(
            "INSERT INTO posts (user_id,title,body,destination,category,tags) VALUES (?,?,?,?,?,?)",
            (user_id, title.strip(), body.strip(), norm_dest(destination), category, ",".join(tags)),
        )
        return cur.lastrowid


def list_posts(destination="", category="", q="", viewer_id=0, limit=100):
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like_q = f"%{escaped}%"
    with conn() as c:
        rows = c.execute(
            """
            SELECT p.*, u.username,
              (SELECT COUNT(*) FROM likes l WHERE l.post_id=p.id) AS like_count,
              (SELECT COUNT(*) FROM comments m WHERE m.post_id=p.id) AS comment_count,
              EXISTS(SELECT 1 FROM likes l WHERE l.post_id=p.id AND l.user_id=?) AS liked_by_me
            FROM posts p JOIN users u ON u.id=p.user_id
            WHERE (?='' OR lower(p.destination)=lower(?))
              AND (?='' OR p.category=?)
              AND (?='' OR p.title LIKE ? ESCAPE '\\' OR p.body LIKE ? ESCAPE '\\' OR p.tags LIKE ? ESCAPE '\\')
            ORDER BY p.id DESC LIMIT ?
            """,
            (viewer_id, destination, destination, category, category, q, like_q, like_q, like_q, limit),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["tags"] = [t for t in d["tags"].split(",") if t]
        d["liked_by_me"] = bool(d["liked_by_me"])
        out.append(d)
    return out


def post_exists(post_id):
    with conn() as c:
        return c.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is not None


def get_post(post_id, viewer_id=0):
    with conn() as c:
        row = c.execute(
            """
            SELECT p.*, u.username,
              (SELECT COUNT(*) FROM likes l WHERE l.post_id=p.id) AS like_count,
              (SELECT COUNT(*) FROM comments m WHERE m.post_id=p.id) AS comment_count,
              EXISTS(SELECT 1 FROM likes l WHERE l.post_id=p.id AND l.user_id=?) AS liked_by_me
            FROM posts p JOIN users u ON u.id=p.user_id WHERE p.id=?
            """,
            (viewer_id, post_id),
        ).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["tags"] = [t for t in d["tags"].split(",") if t]
    d["liked_by_me"] = bool(d["liked_by_me"])
    return d


def update_post(post_id, title, body, destination, category, tags):
    with conn() as c:
        c.execute(
            "UPDATE posts SET title=?, body=?, destination=?, category=?, tags=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (title.strip(), body.strip(), norm_dest(destination), category, ",".join(tags), post_id),
        )


def delete_post(post_id):
    """Remove a post together with its likes and comments."""
    with conn() as c:
        c.execute("DELETE FROM likes WHERE post_id=?", (post_id,))
        c.execute("DELETE FROM comments WHERE post_id=?", (post_id,))
        c.execute("DELETE FROM posts WHERE id=?", (post_id,))


def get_comment(comment_id):
    with conn() as c:
        return c.execute("SELECT * FROM comments WHERE id=?", (comment_id,)).fetchone()


def delete_comment(comment_id):
    with conn() as c:
        c.execute("DELETE FROM comments WHERE id=?", (comment_id,))


def toggle_like(user_id, post_id):
    with conn() as c:
        row = c.execute("SELECT 1 FROM likes WHERE user_id=? AND post_id=?", (user_id, post_id)).fetchone()
        if row:
            c.execute("DELETE FROM likes WHERE user_id=? AND post_id=?", (user_id, post_id))
            liked = False
        else:
            c.execute("INSERT INTO likes (user_id, post_id) VALUES (?,?)", (user_id, post_id))
            liked = True
        n = c.execute("SELECT COUNT(*) FROM likes WHERE post_id=?", (post_id,)).fetchone()[0]
    return {"liked": liked, "likes": n}


def add_comment(user_id, post_id, body):
    with conn() as c:
        c.execute("INSERT INTO comments (post_id,user_id,body) VALUES (?,?,?)", (post_id, user_id, body.strip()))


def list_comments(post_id):
    with conn() as c:
        rows = c.execute(
            "SELECT m.id, m.body, m.created_at, m.user_id, u.username FROM comments m JOIN users u ON u.id=m.user_id "
            "WHERE m.post_id=? ORDER BY m.id",
            (post_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_destinations():
    with conn() as c:
        rows = c.execute(
            "SELECT destination, COUNT(*) AS posts FROM posts GROUP BY destination ORDER BY posts DESC, destination"
        ).fetchall()
    return [dict(r) for r in rows]


def list_listings(destination=""):
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM listings WHERE ?='' OR lower(destination)=lower(?) ORDER BY sponsored DESC, id",
            (destination, destination),
        ).fetchall()
    return [dict(r) for r in rows]
