
"""Quick checks of the data layer and AI fallback (no web server needed): python tests_logic.py"""
import os, tempfile
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or ("sqlite:///" + os.path.join(tempfile.mkdtemp(), "logic_test.db").replace("\\", "/"))
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ["WANDERLY_ENV_FILE"] = ""   # ignore any local .env so tests never read your settings
os.environ["LOG_LEVEL"] = "WARNING"    # keep test output quiet
from backend import sql_db as db, ai
from backend.security import hash_password, verify_password
from backend.seed import seed_if_empty

assert verify_password("secret1", hash_password("secret1")) and not verify_password("nope", hash_password("secret1"))
db.init_db(); seed_if_empty(); seed_if_empty()   # second call must not duplicate
assert len(db.list_posts()) == 8
tok = db.create_session(db.get_user_by_name("aarav")["id"])
assert db.user_for_token(tok)["username"] == "aarav" and db.user_for_token("bad") is None
m = db.list_posts(destination="manali")
assert len(m) == 3 and all(p["destination"] == "Manali" for p in m)
assert all(p["category"] == "budget" for p in db.list_posts(category="budget"))
assert db.list_posts(q="homestay")
uid = db.get_user_by_name("kabir")["id"]
assert db.toggle_like(uid, 2) == {"liked": True, "likes": 1} and db.toggle_like(uid, 2)["liked"] is False
db.add_comment(uid, 1, "Great tips!"); assert db.list_comments(1)[0]["body"] == "Great tips!"
assert db.list_destinations()[0]["destination"] == "Manali"
assert len(db.list_listings("Manali")) == 3 and db.list_listings("manali")[0]["sponsored"] == 1

t = ai.suggest_tags("Hampta trek", "The trail to the summit camp was tough, carry warm layers.", "Manali")
print("tags:", t); assert t["category"] == "trekking" and t["source"] == "rules"
s = ai.summarize_destination("Manali", m)
print("summary:", s)
assert s["top_tips"] and s["common_mistakes"] and "April" in s["best_season"] and "Rs" in s["budget_range"]
assert ai.summarize_destination("Nowhere", [])["post_count"] == 0
from backend.ratelimit import RateLimiter
rl = RateLimiter(2, 60)
assert rl.allow("k", now=0) and rl.allow("k", now=1) and not rl.allow("k", now=2)
assert rl.allow("other", now=2) and rl.allow("k", now=61.5)   # window slides; keys are independent
# like/unlike is idempotent per call and never raises on repeat
a = db.get_user_by_name("aarav")["id"]
assert db.toggle_like(a, 2)["liked"] is True and db.toggle_like(a, 2)["liked"] is False
# summaries are cached per (destination, posts)
assert ai.summarize_destination("Manali", m) == ai.summarize_destination("Manali", m)
print("ALL OK")
