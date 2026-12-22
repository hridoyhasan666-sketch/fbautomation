"""
"Guess the quote" posts: a public-domain quote on the card, a one-line guessing question in the caption.
No AI needed - quotes come from the checked library in data/quotes.yaml.
The answer is stored in source_line and shown only in the Telegram approval message.
"""

import os
import random
import uuid
from typing import Dict, Any, Optional, List
import yaml
from utils.config import CONFIG
from db.database import save_post, get_connection
from render.card import CardRenderer

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUOTES_PATH = os.path.join(BASE_DIR, "data", "quotes.yaml")
# Reel-only quotes curated from a large quote dataset against prompts/quote_standard.md. Kept apart from the
# checked public-domain library: they are never used on guess-the-quote cards.
REEL_QUOTES_PATH = os.path.join(BASE_DIR, "data", "quotes_reels.yaml")
USER_QUOTES_PATH = os.path.join(BASE_DIR, "data", "quotes_user.yaml")

QUESTIONS = {
    "writer": [
        "Can you guess the writer? ✍️",
        "Who wrote this? Guess in the comments 👇",
        "Can you name the writer behind these words?",
        "Guess the author 🤔",
    ],
    "book": [
        "Can you guess the book? 📖",
        "Which book is this line from? 👇",
        "Name the book 📚",
        "Guess the book this came from 🤔",
    ],
}


def load_quotes() -> List[Dict[str, Any]]:
    with open(QUOTES_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f).get("quotes", [])


def load_reel_quotes() -> List[Dict[str, Any]]:
    """Every quote reels may use: the checked library plus data/quotes_reels.yaml (if present)."""
    quotes = load_quotes()
    if os.path.exists(REEL_QUOTES_PATH):
        with open(REEL_QUOTES_PATH, encoding="utf-8") as f:
            quotes += (yaml.safe_load(f) or {}).get("quotes", [])
    return quotes


def load_user_quotes() -> List[Dict[str, Any]]:
    """The page owner's own picks (data/quotes_user.yaml), in file order."""
    if not os.path.exists(USER_QUOTES_PATH):
        return []
    with open(USER_QUOTES_PATH, encoding="utf-8") as f:
        return [q for q in (yaml.safe_load(f) or {}).get("quotes", []) if q.get("text") and q.get("vibes")]


def next_user_quote() -> Optional[Dict[str, Any]]:
    """The next owner's pick never made into a post (rejected ones are not offered again),
    or None when all are used or today's share (reels.user_quotes_per_day) is already made."""
    picks = load_user_quotes()
    if not picks:
        return None
    per_day = int(CONFIG.get("reels", {}).get("user_quotes_per_day", 2))
    with get_connection() as conn:
        made = {r["topic"] for r in conn.execute("SELECT topic FROM posts WHERE topic LIKE 'user-%'")}
        today = conn.execute("SELECT COUNT(*) FROM posts WHERE topic LIKE 'user-%' "
                             "AND date(created_at) = date('now')").fetchone()[0]
    if today >= per_day:
        return None
    return next((q for q in picks if q["id"] not in made), None)


def used_quote_ids() -> List[str]:
    """Quote ids already posted or queued as cards or reels, most recent first (rejected ones can be reused)."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT topic FROM posts WHERE (seed_id = 'quotes' OR format IN ('guess_quote', 'quote_reel')) "
            "AND status != 'rejected' "
            "ORDER BY created_at DESC").fetchall()
    return [r["topic"] for r in rows]


def pick_quote() -> Dict[str, Any]:
    quotes = load_quotes()
    used = used_quote_ids()
    fresh = [q for q in quotes if q["id"] not in used]
    if fresh:
        return random.choice(fresh)
    # Every quote used: reuse the one posted longest ago.
    order = {qid: i for i, qid in enumerate(used)}
    return max(quotes, key=lambda q: order.get(q["id"], -1))


def build_caption(ask: str) -> str:
    tags = (CONFIG.get("quotes", {}).get("hashtags", {}).get(ask, [])
            + CONFIG.get("caption", {}).get("brand_hashtags", []))
    return f"{random.choice(QUESTIONS[ask])}\n\n{' '.join(tags)}"


def generate_quote_post(renderer: Optional[CardRenderer] = None) -> Dict[str, Any]:
    q = pick_quote()
    ask = q.get("ask") or random.choice(["writer", "book"])
    post_id = f"post-{uuid.uuid4().hex[:8]}"
    card_path = (renderer or CardRenderer()).render_quote_card(q["text"], ask, post_id)
    answer = f"{q['author']} — {q['book']} ({q['year']})"
    if q.get("note"):
        answer += f" · {q['note']}"
    record = {
        "post_id": post_id,
        "seed_id": "quotes",
        "candidate_id": q["id"],
        "format": "guess_quote",
        "pillar": "quotes",
        "topic": q["id"],
        "selected_hook": q["text"][:200],
        "body": q["text"],
        "source_line": answer,
        "full_caption": build_caption(ask),
        "card_image_path": card_path,
        "status": "pending_approval",
    }
    save_post(record)
    print(f"[Quotes] Created {post_id}: {q['id']} (ask={ask}).")
    return record
