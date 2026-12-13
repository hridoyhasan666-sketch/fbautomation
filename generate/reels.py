"""
Quote reels: a public-domain quote read slowly over 1-3 calm, mood-matched illustrations.
No AI text: quotes come from data/quotes.yaml (same rotation as the photocards),
pictures from assets/backgrounds/<mood>/ (least recently used first), voice from Kokoro.

The video is uploaded to Cloudflare R2; the database keeps only its key (posts.media_key).
Nothing reaches Facebook until the reel is approved in Telegram.
"""

import os
import random
import uuid
from typing import Any, Dict, List, Optional

from utils.config import CONFIG
from db.database import save_post, get_connection
from generate.quotes import pick_quote, QUESTIONS
from render.quote_reel import render_quote_reel, images_for_length

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REEL_CFG = CONFIG.get("reels", {})
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _abs(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


def _rel(path: str) -> str:
    return os.path.relpath(path, BASE_DIR).replace("\\", "/")


def list_backgrounds(mood: Optional[str] = None) -> List[str]:
    root = _abs(REEL_CFG.get("backgrounds_dir", "assets/backgrounds"))
    folders = [os.path.join(root, mood)] if mood else [os.path.join(root, d) for d in sorted(os.listdir(root))]
    out = []
    for f in folders:
        if os.path.isdir(f):
            out += [_rel(os.path.join(f, n)) for n in sorted(os.listdir(f)) if n.lower().endswith(IMAGE_EXT)]
    return out


def recent_backgrounds() -> List[str]:
    """Background files used by reels, most recent first."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT bg_assets FROM posts WHERE media_type = 'reel' AND bg_assets IS NOT NULL "
            "AND status != 'rejected' ORDER BY created_at DESC LIMIT 200").fetchall()
    return [b for r in rows for b in (r["bg_assets"] or "").split(",") if b]


def pick_backgrounds(moods: List[str], n: int) -> List[str]:
    """Up to n pictures that match the quote's moods, never-used and least-recently-used first."""
    pool, mood_rank = [], {}
    for i, m in enumerate(moods):
        for p in list_backgrounds(m):
            if p not in mood_rank:
                mood_rank[p] = i
                pool.append(p)
    if not pool:
        pool = list_backgrounds()
        mood_rank = {p: 0 for p in pool}
        if pool:
            print(f"[Reels] No backgrounds for moods {moods}; using any folder. Add some to assets/backgrounds/.")
    if not pool:
        raise RuntimeError("No background images in assets/backgrounds/. Add some before making reels.")

    recent = recent_backgrounds()
    last_used = {}
    for i, p in enumerate(recent):
        last_used.setdefault(p, i)            # 0 = used most recently
    never = len(recent) + 1
    pool.sort(key=lambda p: (-last_used.get(p, never), mood_rank[p], random.random()))
    return pool[:max(1, min(n, len(pool)))]


def pick_music() -> Optional[str]:
    folder = _abs(REEL_CFG.get("audio_dir", "assets/audio"))
    if not os.path.isdir(folder):
        return None
    tracks = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith((".mp3", ".wav", ".m4a", ".ogg"))]
    return random.choice(tracks) if tracks else None


def build_caption(q: Dict[str, Any], reveal: bool) -> str:
    tags = REEL_CFG.get("hashtags", []) + CONFIG.get("caption", {}).get("brand_hashtags", [])
    if reveal:
        head = f"— {q['author']}, {q['book']} ({q['year']})" if q.get("book") else f"— {q['author']}"
    else:
        head = random.choice(QUESTIONS["writer"])
    return f"{head}\n\n{' '.join(tags)}".strip()


def generate_quote_reel() -> Optional[Dict[str, Any]]:
    from storage import r2
    in_ci = os.getenv("GITHUB_ACTIONS") == "true"
    if in_ci and not r2.is_configured():
        raise RuntimeError("R2 secrets are missing: reels can't be stored for the approval run.")

    q = pick_quote()
    reveal = bool(REEL_CFG.get("reveal_author", True))
    words = len(q["text"].split())
    n = images_for_length(words, int(REEL_CFG.get("max_images", 3)))
    images = pick_backgrounds(q.get("mood") or [], n)

    post_id = f"post-{uuid.uuid4().hex[:8]}"
    out = _abs(os.path.join(REEL_CFG.get("output_dir", "data/rendered_reels"), f"reel_{post_id}.mp4"))
    info = render_quote_reel(q, [_abs(p) for p in images], out, music=pick_music(), reveal=reveal,
                             options=REEL_CFG.get("render", {}))
    used = images[:info.get("images", len(images))]

    media_key = None
    if r2.is_configured():
        try:
            media_key = r2.upload(out, f"reels/{post_id}.mp4")
        except r2.R2LimitError as e:
            # Free-tier guard tripped: make no reel rather than risk any R2 charge.
            print(f"[Reels] {e} No reel made.")
            os.remove(out)
            from bot.telegram_bot import TelegramApprovalBot
            TelegramApprovalBot().notify(f"⚠️ Reel not made: {e} Nothing was uploaded, so nothing is charged.")
            return None

    answer = f"{q['author']} — {q['book']} ({q['year']})"
    if q.get("note"):
        answer += f" · {q['note']}"
    record = {
        "post_id": post_id,
        "seed_id": "quotes",
        "candidate_id": q["id"],
        "format": "quote_reel",
        "pillar": "quotes",
        "topic": q["id"],
        "selected_hook": q["text"][:200],
        "body": q["text"],
        "source_line": answer,
        "full_caption": build_caption(q, reveal),
        "card_image_path": "",
        "reel_video_path": _rel(out),
        "media_type": "reel",
        "media_key": media_key,
        "bg_assets": ",".join(used),
        "status": "pending_approval",
    }
    save_post(record)
    print(f"[Reels] Created {post_id}: {q['id']} over {', '.join(used)} ({info['seconds']}s).")
    return record
