# Wanderly: community-driven travel platform with AI insights

## Run it (about 2 minutes)
```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.main:app --reload
```
Open http://127.0.0.1:8000  (API docs at /docs).
Demo logins: `aarav`, `meera`, `kabir`, password `demo1234`. The first start creates and seeds `backend/wanderly.db`.

## Optional: real LLM output
Set `ANTHROPIC_API_KEY` (and optionally `AI_MODEL`) in your environment before starting.
Without a key, the AI features use a rule-based fallback and the UI says so.

## What is in the MVP
- Sign up / log in (salted PBKDF2 hashes, bearer session tokens)
- Create posts with destination, category and tags; feed filtered by destination, category and search
- Likes and comments
- AI: tag/category suggestion when writing a post; destination summary (top tips, common mistakes, best season, budget range)
- Commercial layer: "Recommended stays & tours" cards with a labelled Sponsored badge (demo data, placeholder links)

## Structure
- `backend/db.py` schema and queries, `backend/ai.py` AI features, `backend/main.py` routes, `backend/seed.py` sample data
- `frontend/` plain HTML/CSS/JS (no build step)
- `python tests_logic.py` checks the data layer and AI fallback without a server

## Future work
- Semantic search using embeddings
- AI-powered itinerary generation
- Spam and fake-review detection
- Improved moderation and deployment
