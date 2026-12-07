"""AI features: auto-tagging and destination summarising.

If ANTHROPIC_API_KEY is set, a language model is used. Otherwise (or on any error)
a transparent rule-based fallback runs, so the demo always works offline.
Each result carries "source": "llm" or "rules" so the UI can show which was used.
"""
import json
import logging
import re
import threading
import time
import urllib.request

from .config import get_settings

log = logging.getLogger("wanderly.ai")

CATEGORIES = ["budget", "solo", "food", "trekking", "culture", "stay", "transport", "safety", "remote-work"]

KEYWORDS = {
    "budget": ["cheap", "budget", "afford", "free", "save", "discount", "rs", "inr", "₹", "$", "cost", "price"],
    "solo": ["solo", "alone", "hostel", "single traveller", "single traveler"],
    "food": ["food", "eat", "cafe", "café", "restaurant", "momo", "thali", "street food", "breakfast", "dinner"],
    "trekking": ["trek", "hike", "trail", "summit", "camp", "peak", "altitude", "base camp"],
    "culture": ["temple", "festival", "museum", "culture", "heritage", "local", "village", "monastery"],
    "stay": ["stay", "hotel", "homestay", "hostel", "room", "check-in", "booking"],
    "transport": ["bus", "buses", "train", "taxi", "cab", "flight", "road", "drive", "bike", "scooter", "metro"],
    "safety": ["safe", "scam", "avoid", "danger", "warning", "landslide", "police", "overpriced"],
    "remote-work": ["wifi", "wi-fi", "remote", "workation", "laptop", "coworking", "work from", "internet"],
}

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]
SEASONS = ["summer", "monsoon", "winter", "spring", "autumn", "fall", "peak season", "off-season", "off season"]


# ---------------------------------------------------------------- LLM helper
def _call_llm(system: str, user: str, max_tokens: int = 700):
    settings = get_settings()
    key = settings.anthropic_api_key
    if not key:
        return None
    payload = {
        "model": settings.ai_model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    except Exception as exc:  # network/API failure: fall back to rule-based output
        # Log only the error type: messages can echo request details.
        log.warning("llm_call_failed", extra={"error_type": type(exc).__name__})
        return None


def _parse_json(text):
    if not text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None



# ---------------------------------------------------------------- tagging

TAG_RULES = {
    "solo-travel": ["solo", "alone", "travelling alone", "traveling alone"],
    "hostel": ["hostel", "dormitory", "dorm"],
    "budget-travel": ["budget", "cheap", "affordable", "low cost", "low-cost", "expenses"],
    "backpacking": ["backpacking", "backpacker"],
    "local-food": ["local food", "traditional food", "local cuisine"],
    "cafes": ["cafe", "café", "coffee shop", "restaurant"],
    "street-food": ["street food", "momos", "thali"],
    "trekking": ["trek", "trekking", "hiking", "hike"],
    "camping": ["camping", "camp", "tent"],
    "heritage": ["heritage", "historical", "history"],
    "culture": ["culture", "cultural", "tradition", "festival"],
    "homestay": ["homestay", "guesthouse", "guest house"],
    "accommodation": ["hotel", "resort", "room", "stay"],
    "public-transport": ["bus", "train", "metro", "public transport"],
    "road-trip": ["road trip", "self drive", "driving"],
    "travel-safety": ["safety", "safe", "scam", "danger", "warning"],
    "remote-work": ["remote work", "workation", "coworking", "work from"],
    "wifi": ["wifi", "wi-fi", "internet"],
}

CATEGORY_WEIGHTS = {
    "budget": ["budget", "cheap", "affordable", "low cost", "low-cost", "save money"],
    "solo": ["solo", "alone", "travelling alone", "traveling alone", "solo traveller"],
    "food": ["food", "eat", "cafe", "café", "restaurant", "momo", "thali", "street food"],
    "trekking": ["trek", "trekking", "hike", "hiking", "trail", "summit", "base camp"],
    "culture": ["temple", "festival", "museum", "culture", "heritage", "monastery"],
    "stay": ["stay", "hotel", "homestay", "hostel", "accommodation"],
    "transport": ["bus", "train", "taxi", "cab", "flight", "road", "metro"],
    "safety": ["safe", "scam", "avoid", "danger", "warning", "landslide"],
    "remote-work": ["wifi", "wi-fi", "remote work", "workation", "coworking"],
}


def _contains_phrase(text: str, phrase: str) -> bool:
    """Match a complete word or phrase, not a substring inside another word."""
    pattern = r"(?<!\w)" + re.escape(phrase.lower()) + r"(?!\w)"
    return bool(re.search(pattern, text.lower()))


def _clean_tag(tag: str) -> str:
    """Convert a tag into a short, consistent lowercase slug."""
    tag = re.sub(r"[^a-zA-Z0-9\s-]", "", tag.lower())
    return re.sub(r"[\s-]+", "-", tag).strip("-")[:24]


def suggest_tags(title: str, body: str, destination: str = "") -> dict:
    text = f"{title}\n{body}".strip()

    system = (
        "You are an expert travel-content classifier. Understand the meaning "
        "of the travel post, not just individual keywords. "
        "Choose the single most relevant category from: "
        + json.dumps(CATEGORIES)
        + ". Return 3 to 5 concise, useful, lowercase tags. "
        "Include relevant destination, activity, travel style or practical "
        "information when supported by the text. "
        "Do not invent places or experiences. "
        'Return ONLY valid JSON: {"category": "...", "tags": ["...", "..."]}.'
    )

    user = (
        f"Destination: {destination or 'Not specified'}\n"
        f"Post title: {title}\n"
        f"Post content: {body}"
    )

    parsed = _parse_json(_call_llm(system, user, 200))

    if parsed and isinstance(parsed, dict):
        category = parsed.get("category")
        raw_tags = parsed.get("tags")

        if category in CATEGORIES and isinstance(raw_tags, list):
            tags = []
            for item in raw_tags:
                if isinstance(item, str):
                    cleaned = _clean_tag(item)
                    if cleaned and cleaned not in tags:
                        tags.append(cleaned)

            destination_tag = _clean_tag(destination) if destination else ""
            if destination_tag and destination_tag not in tags:
                tags.insert(0, destination_tag)

            if len(tags) >= 2:
                return {
                    "category": category,
                    "tags": tags[:5],
                    "source": "llm",
                }

    return _rule_tags(text, destination)


def _rule_tags(text: str, destination: str) -> dict:
    """
    Offline tagging fallback.
    Gives more importance to the post title than the body.
    """

    parts = text.split("\n", 1)
    title = parts[0].lower()
    body = parts[1].lower() if len(parts) > 1 else ""

    scores = {}

    for category, phrases in CATEGORY_WEIGHTS.items():
        title_score = sum(
            3 if " " in phrase else 2
            for phrase in phrases
            if _contains_phrase(title, phrase)
        )

        body_score = sum(
            2 if " " in phrase else 1
            for phrase in phrases
            if _contains_phrase(body, phrase)
        )

        # Explicitly recognise "solo" in a title.
        if category == "solo" and _contains_phrase(title, "solo"):
            title_score += 4

        scores[category] = (
            title_score + body_score,
            title_score,
            body_score,
        )

    ranked = sorted(
        scores.items(),
        key=lambda item: item[1],
        reverse=True,
    )

    category = ranked[0][0] if ranked[0][1][0] > 0 else "culture"

    # Match discovery tags across title and body.
    low = f"{title} {body}"

    matched_tags = []

    for tag, phrases in TAG_RULES.items():
        matches = sum(
            1 for phrase in phrases
            if _contains_phrase(low, phrase)
        )

        if matches:
            matched_tags.append((tag, matches))

    matched_tags.sort(key=lambda item: item[1], reverse=True)

    tags = []
    destination_tag = _clean_tag(destination) if destination else ""

    if destination_tag:
        tags.append(destination_tag)

    for tag, _ in matched_tags:
        if tag not in tags:
            tags.append(tag)

    if category not in tags:
        tags.append(category)

    return {
        "category": category,
        "tags": tags[:5],
        "source": "rules",
    }


# ---------------------------------------------------------------- summariser
_SUMMARY_CACHE: dict = {}
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_TTL = {"llm": 900, "rules": 60}   # seconds; LLM results are the costly ones
_SUMMARY_MAX_ENTRIES = 256


def _summary_key(destination: str, posts: list):
    # Changes whenever a post is added, deleted or edited, so stale summaries are never served.
    return destination.lower(), tuple(sorted((p["id"], str(p.get("updated_at"))) for p in posts))


def summarize_destination(destination: str, posts: list) -> dict:
    """Cached wrapper: the same destination with the same posts is summarised once, not per request."""
    if not posts:
        return _summarize_destination(destination, posts)
    key = _summary_key(destination, posts)
    now = time.monotonic()
    with _SUMMARY_LOCK:
        hit = _SUMMARY_CACHE.get(key)
        if hit and hit[0] > now:
            return dict(hit[1])
    result = _summarize_destination(destination, posts)
    ttl = _SUMMARY_TTL.get(result.get("source"), 60)
    with _SUMMARY_LOCK:
        if len(_SUMMARY_CACHE) >= _SUMMARY_MAX_ENTRIES:
            for k in [k for k, v in _SUMMARY_CACHE.items() if v[0] <= now]:
                del _SUMMARY_CACHE[k]
            if len(_SUMMARY_CACHE) >= _SUMMARY_MAX_ENTRIES:
                _SUMMARY_CACHE.clear()
        _SUMMARY_CACHE[key] = (now + ttl, dict(result))
    return result


def _summarize_destination(destination: str, posts: list) -> dict:
    if not posts:
        return {"destination": destination, "post_count": 0, "top_tips": [], "common_mistakes": [],
                "best_season": "Not enough data", "budget_range": "Not enough data", "source": "rules"}
    corpus = "\n\n".join(f"[Post {p['id']}] {p['title']}\n{p['body']}" for p in posts[:25])
    system = (
        "You summarise community travel posts. Use ONLY information in the posts; do not add outside facts. "
        "If something is not mentioned, write 'Not mentioned'. Reply with ONLY a JSON object: "
        '{"top_tips": [up to 5 strings], "common_mistakes": [up to 3 strings], '
        '"best_season": string, "budget_range": string}.'
    )
    parsed = _parse_json(_call_llm(system, f"Destination: {destination}\n\n{corpus}", 700))
    if parsed and isinstance(parsed.get("top_tips"), list):
        return {
            "destination": destination, "post_count": len(posts),
            "top_tips": [str(t) for t in parsed.get("top_tips", [])][:5],
            "common_mistakes": [str(t) for t in parsed.get("common_mistakes", [])][:3],
            "best_season": str(parsed.get("best_season", "Not mentioned")),
            "budget_range": str(parsed.get("budget_range", "Not mentioned")),
            "source": "llm",
        }
    return _rule_summary(destination, posts)


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.strip()) > 15]


def _rule_summary(destination: str, posts: list) -> dict:
    tip_words = ("should", "best", "carry", "book", "try", "make sure", "tip", "recommend", "worth", "pack")
    mistake_words = ("avoid", "mistake", "don't", "do not", "scam", "overpriced", "regret", "skip", "missed")
    by_likes = sorted(posts, key=lambda p: p.get("like_count", 0), reverse=True)

    tips, mistakes = [], []
    for p in by_likes:
        for s in _sentences(p["body"]):
            low = s.lower()
            if any(w in low for w in mistake_words) and len(mistakes) < 3 and s not in mistakes:
                mistakes.append(s)
            elif any(w in low for w in tip_words) and len(tips) < 5 and s not in tips:
                tips.append(s)

    all_text = " ".join(p["title"] + " " + p["body"] for p in posts).lower()
    month_hits = {m: all_text.count(m) for m in MONTHS if all_text.count(m)}
    season_hits = {s: all_text.count(s) for s in SEASONS if all_text.count(s)}
    if month_hits:
        top = sorted(month_hits, key=month_hits.get, reverse=True)[:2]
        season = "Most mentioned months: " + ", ".join(m.title() for m in top)
    elif season_hits:
        season = "Most mentioned: " + max(season_hits, key=season_hits.get).title()
    else:
        season = "Not mentioned"

    amounts = []
    for m in re.finditer(r"(₹|rs\.?|inr|\$|usd)\s?([\d,]{2,7})", all_text):
        try:
            amounts.append((m.group(1), int(m.group(2).replace(",", ""))))
        except ValueError:
            pass
    if amounts:
        sym = amounts[0][0].upper().replace("RS.", "Rs").replace("RS", "Rs")
        vals = [a for _, a in amounts]
        budget = f"{sym} {min(vals):,} to {max(vals):,} (as mentioned in posts)"
    else:
        budget = "Not mentioned"

    return {"destination": destination, "post_count": len(posts), "top_tips": tips,
            "common_mistakes": mistakes, "best_season": season, "budget_range": budget, "source": "rules"}
