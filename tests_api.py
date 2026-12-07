"""API tests for core features. Run from the project root:  python tests_api.py
Uses a temporary database, so your real wanderly.db is never touched."""
import os
import tempfile
import warnings

warnings.filterwarnings("ignore")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or ("sqlite:///" + os.path.join(tempfile.mkdtemp(), "api_test.db").replace("\\", "/"))
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["WANDERLY_ENV_FILE"] = ""   # ignore any local .env so tests never read your settings
os.environ["LOG_LEVEL"] = "WARNING"    # keep test output quiet

from fastapi.testclient import TestClient  # noqa: E402
from backend.main import app  # noqa: E402

passed = 0


def check(name, cond):
    global passed
    assert cond, f"FAILED: {name}"
    passed += 1
    print(f"  ok  {name}")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


with TestClient(app) as c:
    print("Auth")
    r = c.post("/api/signup", json={"username": "tester", "password": "secret1"})
    check("signup works", r.status_code == 200 and "token" in r.json())
    check("duplicate signup rejected", c.post("/api/signup", json={"username": "tester", "password": "secret1"}).status_code == 409)
    check("short password rejected", c.post("/api/signup", json={"username": "newbie", "password": "123"}).status_code == 422)
    check("bad username rejected", c.post("/api/signup", json={"username": "a b!", "password": "secret1"}).status_code == 422)
    check("wrong password rejected", c.post("/api/login", json={"username": "tester", "password": "wrongpw"}).status_code == 401)
    tok = c.post("/api/login", json={"username": "tester", "password": "secret1"}).json()["token"]
    other = c.post("/api/login", json={"username": "meera", "password": "demo1234"}).json()["token"]
    check("/me returns the user", c.get("/api/me", headers=auth(tok)).json()["username"] == "tester")

    print("Posts: create / read / validate")
    post = {"title": "Kasol weekend", "body": "Stay in Kasol for Rs 800 a night, try the cafes.",
            "destination": "  kasol ", "category": "budget", "tags": ["Kasol", "kasol", "a" * 80, "", "cheap"]}
    check("create needs login", c.post("/api/posts", json=post).status_code == 401)
    pid = c.post("/api/posts", json=post, headers=auth(tok)).json()["id"]
    got = c.get(f"/api/posts/{pid}").json()
    check("destination normalised", got["destination"] == "Kasol")
    check("new post has no updated_at until edited", got["updated_at"] is None)
    check("tags cleaned (dedup, trim, cap)", got["tags"] == ["kasol", "a" * 24, "cheap"])
    check("unknown category rejected", c.post("/api/posts", json={**post, "category": "nope"}, headers=auth(tok)).status_code == 422)
    check("blank title rejected", c.post("/api/posts", json={**post, "title": "     "}, headers=auth(tok)).status_code == 422)
    check("missing post -> 404", c.get("/api/posts/99999").status_code == 404)

    print("Posts: edit / delete / ownership")
    edit = {**post, "title": "Kasol weekend (updated)", "category": "food", "tags": ["cafes"]}
    check("other user cannot edit", c.put(f"/api/posts/{pid}", json=edit, headers=auth(other)).status_code == 403)
    check("anonymous cannot edit", c.put(f"/api/posts/{pid}", json=edit).status_code == 401)
    r = c.put(f"/api/posts/{pid}", json=edit, headers=auth(tok))
    check("owner can edit", r.status_code == 200 and r.json()["title"].endswith("(updated)") and r.json()["category"] == "food")
    check("edit sets updated_at", r.json()["updated_at"] is not None)
    check("other user cannot delete", c.delete(f"/api/posts/{pid}", headers=auth(other)).status_code == 403)

    print("Likes and comments")
    check("like needs login", c.post(f"/api/posts/{pid}/like").status_code == 401)
    check("like adds", c.post(f"/api/posts/{pid}/like", headers=auth(other)).json() == {"liked": True, "likes": 1})
    check("like toggles off", c.post(f"/api/posts/{pid}/like", headers=auth(other)).json() == {"liked": False, "likes": 0})
    check("like on missing post -> 404", c.post("/api/posts/99999/like", headers=auth(tok)).status_code == 404)
    c.post(f"/api/posts/{pid}/like", headers=auth(other))
    check("liked_by_me reflects the viewer", c.get(f"/api/posts/{pid}", headers=auth(other)).json()["liked_by_me"] is True
          and c.get(f"/api/posts/{pid}").json()["liked_by_me"] is False)
    feed_item = next(p for p in c.get("/api/posts", headers=auth(other)).json() if p["id"] == pid)
    check("feed carries like/comment counts in one query", feed_item["like_count"] == 1 and feed_item["comment_count"] == 0)
    cm = c.post(f"/api/posts/{pid}/comments", json={"body": "Nice tips!"}, headers=auth(other)).json()
    check("comment added", len(cm) == 1 and cm[0]["username"] == "meera")
    check("blank comment rejected", c.post(f"/api/posts/{pid}/comments", json={"body": "   "}, headers=auth(tok)).status_code == 422)
    cid = cm[0]["id"]
    check("non-author cannot delete comment", c.delete(f"/api/comments/{cid}", headers=auth(tok)).status_code == 403)
    check("author deletes own comment", c.delete(f"/api/comments/{cid}", headers=auth(other)).status_code == 200)
    check("comment is gone", c.get(f"/api/posts/{pid}/comments").json() == [])

    print("Search and filters")
    check("search finds by body text", any(p["id"] == pid for p in c.get("/api/posts?q=cafes").json()))
    check("search '%' is literal, not a wildcard", c.get("/api/posts?q=%25").json() == [])
    check("destination filter is case-insensitive", all(p["destination"] == "Manali" for p in c.get("/api/posts?destination=manali").json()))
    check("category filter", all(p["category"] == "food" for p in c.get("/api/posts?category=food").json()))
    check("combined filters narrow results", len(c.get("/api/posts?destination=Kasol&category=food").json()) == 1)

    print("Deleting a post removes its likes and comments")
    c.post(f"/api/posts/{pid}/comments", json={"body": "Another one"}, headers=auth(other))
    check("owner can delete", c.delete(f"/api/posts/{pid}", headers=auth(tok)).status_code == 200)
    check("deleted post is gone", c.get(f"/api/posts/{pid}").status_code == 404)
    check("delete twice -> 404", c.delete(f"/api/posts/{pid}", headers=auth(tok)).status_code == 404)
    from sqlalchemy import func, select
    from backend.database import SessionLocal
    from backend.models import Like, Comment
    with SessionLocal() as session:
        orphans = (
            session.scalar(select(func.count()).select_from(Like).where(Like.post_id == pid))
            + session.scalar(select(func.count()).select_from(Comment).where(Comment.post_id == pid))
        )
    check("no orphaned likes/comments", orphans == 0)

    print("Logout")
    check("logout succeeds", c.post("/api/logout", headers=auth(tok)).status_code == 200)
    check("token is dead after logout", c.get("/api/me", headers=auth(tok)).status_code == 401)

    print("AI endpoints (rule-based fallback)")
    t = c.post("/api/ai/suggest-tags", json={"title": "x", "body": "Warm layers and a quiet evening walk by the river"}, headers=auth(other)).json()
    check("tagger no longer matches 'rs' inside 'layers'", t["category"] != "budget")
    check("tagger needs login", c.post("/api/ai/suggest-tags", json={"body": "long enough body text"}).status_code == 401)
    s = c.get("/api/destinations/Manali/summary").json()
    check("summary endpoint works", s["post_count"] == 3 and s["source"] == "rules")
    check("repeat summary is served identically (cached)", c.get("/api/destinations/Manali/summary").json() == s)
    check("/api/meta exposes the demo-login hint in development", c.get("/api/meta").json() == {"demo_login": True})

print(f"\nALL {passed} CHECKS PASSED")