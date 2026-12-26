"""
Reels by vibe. Each reel has one vibe (config.yaml -> reel_vibes), and everything follows it:
  - text: new lines written by Gemini in the writer persona for that vibe, or (`quote_share` of the
    time) a checked public-domain quote from data/quotes.yaml tagged with that vibe. Either way it must
    pass the quote standard (prompts/quote_standard.md, judged in generate/quote_standard.py);
  - music: a copyright-free track from assets/audio/<vibe>/;
  - pictures: 1-3 no-face backgrounds that suit the vibe (assets/backgrounds/labels.yaml), from the quote's
    own mood folders first, then the vibe's;
  - pace: how long captions stay, how fast pictures zoom and dissolve.
If Gemini fails, the reel falls back to a classic quote with the reflective or cozy vibe: never filler text.

The video is uploaded to Cloudflare R2; the database keeps only its key (posts.media_key).
Nothing reaches Facebook until the reel is approved in Telegram.
"""

import difflib
import os
import random
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import yaml

from utils.config import CONFIG
from db.database import save_post, get_connection, get_recent_hooks, add_hook_to_history
from generate.youtube_seo import write_seo
from generate.quotes import load_reel_quotes, used_quote_ids, next_user_quote, QUESTIONS
from render.quote_reel import render_letter_reel, render_quote_reel, render_text_reel, images_for_length

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REEL_CFG = CONFIG.get("reels", {})
VIBES: Dict[str, Dict] = CONFIG.get("reel_vibes", {})
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
AUDIO_EXT = (".mp3", ".wav", ".m4a", ".ogg")

# Search and recommendations go by what a post is about, so captions must say it (2026-12-26).
CAPTION_TOPIC = ("The first sentence must name, in everyday words, the feeling or situation the text is about "
                 "(for example missing someone, letting go, feeling tired). Don't bring in phones, apps, scrolling, "
                 "notifications or social media unless the text itself is about them.")


def _abs(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


def _rel(path: str) -> str:
    return os.path.relpath(path, BASE_DIR).replace("\\", "/")


# ---------------------------------------------------------------- pictures and music

def list_backgrounds(mood: Optional[str] = None) -> List[str]:
    root = _abs(REEL_CFG.get("backgrounds_dir", "assets/backgrounds"))
    folders = [os.path.join(root, mood)] if mood else [os.path.join(root, d) for d in sorted(os.listdir(root))]
    out = []
    for f in folders:
        if os.path.isdir(f):
            out += [_rel(os.path.join(f, n)) for n in sorted(os.listdir(f)) if n.lower().endswith(IMAGE_EXT)]
    return out


def _recent_reel_pictures() -> List[List[str]]:
    """The pictures of each recent reel, newest reel first (rejected reels don't count)."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT bg_assets FROM posts WHERE media_type = 'reel' AND bg_assets IS NOT NULL "
            "AND status != 'rejected' ORDER BY created_at DESC LIMIT 200").fetchall()
    return [[b for b in (r["bg_assets"] or "").split(",") if b] for r in rows]


def _least_recent(pool: List[str], recent: List[str], rank: Optional[Dict[str, int]] = None) -> List[str]:
    last_used = {}
    for i, p in enumerate(recent):
        last_used.setdefault(p, i)            # 0 = used most recently
    never = len(recent) + 1
    rank = rank or {}
    return sorted(pool, key=lambda p: (-last_used.get(p, never), rank.get(p, 0), random.random()))


def painting_paths() -> set:
    """Backgrounds that are classic paintings: the rows of the table in assets/backgrounds/SOURCES.md.
    Everything else (the page's own illustrations) counts as an illustration."""
    root = _abs(REEL_CFG.get("backgrounds_dir", "assets/backgrounds"))
    try:
        text = open(os.path.join(root, "SOURCES.md"), encoding="utf-8").read()
    except OSError:
        return set()
    rel_root = _rel(root)
    return {f"{rel_root}/{m}" for m in re.findall(r"^\| `([^`]+)` \|", text, flags=re.M)}


def picture_labels() -> Dict[str, List[str]]:
    """File name -> the reel types an illustration suits (assets/backgrounds/labels.yaml)."""
    path = os.path.join(_abs(REEL_CFG.get("backgrounds_dir", "assets/backgrounds")), "labels.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except OSError:
        return {}


def pick_backgrounds(moods: List[str], n: int, kind: Optional[str] = None, vibe: Optional[str] = None,
                     quote_moods: Optional[List[str]] = None) -> List[str]:
    """Up to n pictures that suit the reel. In order of importance:
      1. what is in the picture suits the vibe (labels.yaml; unlabelled pictures suit any vibe);
      2. it wasn't in the last few reels (reels.picture_cooldown);
      3. it is from the quote's own mood folders (quote_moods), then from the vibe's folders (moods);
      4. least recently used first.
    Each reel uses one kind: illustrations, or (painting_share of the time) classic paintings;
    when the chosen kind has nothing suitable in these folders, the other kind is used."""
    own = list(quote_moods or [])
    rank: Dict[str, int] = {}
    for i, m in enumerate(own + [m for m in moods if m not in own]):
        for p in list_backgrounds(m):
            rank.setdefault(p, i)
    labels = picture_labels()

    def suits(p: str) -> bool:
        allowed = labels.get(os.path.basename(p))
        return not vibe or allowed is None or vibe in allowed

    pool = [p for p in rank if suits(p)]
    if not pool:
        print(f"[Reels] No suitable backgrounds for moods {own + list(moods)}; using any folder.")
        pool = [p for p in list_backgrounds() if suits(p)] or list_backgrounds()
    if not pool:
        raise RuntimeError("No background images in assets/backgrounds/. Add some before making reels.")
    paintings = painting_paths()
    want_painting = (kind == "painting") if kind else random.random() < float(REEL_CFG.get("painting_share", 0.25))
    pool = [p for p in pool if (p in paintings) == want_painting] or pool

    reels = _recent_reel_pictures()
    just_used = {p for reel in reels[:int(REEL_CFG.get("picture_cooldown", 4))] for p in reel}
    ordered = _least_recent(pool, [p for reel in reels for p in reel], rank)
    ordered.sort(key=lambda p: (p in just_used, rank.get(p, len(rank)) >= len(own)))  # stable: keeps the order above
    return ordered[:max(1, n)]


def pick_music(vibe: str) -> Optional[str]:
    """The page's chosen track (config reels.music_file) for every reel; otherwise a track from
    assets/audio/<vibe>/, least recently used first."""
    chosen = REEL_CFG.get("music_file")
    if chosen:
        if os.path.exists(_abs(chosen)):
            return chosen
        print(f"[Reels] music_file {chosen} not found; using the vibe's folder.")
    folder = os.path.join(_abs(REEL_CFG.get("audio_dir", "assets/audio")), vibe)
    if not os.path.isdir(folder):
        print(f"[Reels] No music folder for vibe '{vibe}'.")
        return None
    tracks = [_rel(os.path.join(folder, f)) for f in sorted(os.listdir(folder)) if f.lower().endswith(AUDIO_EXT)]
    if not tracks:
        return None
    with get_connection() as conn:
        rows = conn.execute("SELECT source_line FROM posts WHERE media_type = 'reel' AND source_line LIKE '%music: %' "
                            "ORDER BY created_at DESC LIMIT 50").fetchall()
    names = [r["source_line"].rsplit("music: ", 1)[1].strip() for r in rows]
    recent = [t for n in names for t in tracks if os.path.splitext(os.path.basename(t))[0] == n]
    return _least_recent(tracks, recent)[0]


# ---------------------------------------------------------------- text

def _tag(text: str) -> str:
    """'F. Scott Fitzgerald' -> '#FScottFitzgerald'."""
    words = re.sub(r"[^A-Za-z0-9 ]", " ", text).split()
    return "#" + "".join(w[:1].upper() + w[1:] for w in words) if words else ""


def _persona() -> str:
    return open(os.path.join(BASE_DIR, "personas", "core.md"), encoding="utf-8").read()


def _style_ok(text: str) -> Tuple[bool, str]:
    from generate.gates import GateChecker
    return GateChecker().check_style(text)


def _theme(vibe: str) -> str:
    v = VIBES[vibe]
    return f"{v['label']}: {v['brief']}"


def write_vibe_text(vibe: str) -> Optional[Dict[str, Any]]:
    """New reel text for a vibe: 2-5 short caption lines + a caption. Gemini offers 3 options per attempt;
    only one that passes the quote standard (generate/quote_standard.py) is used. None if none passes."""
    from generate.llm import call_json
    from generate.quote_standard import standard, judge, MAX_WORDS
    v = VIBES[vibe]
    recent = get_recent_hooks(limit=40)
    avoid = "\n".join(f"- {h}" for h in recent[:15])
    feedback = ""
    for attempt in range(3):
        prompt = (
            f"{_persona()}\n\n{standard()}\n\n"
            f"You are writing the on-screen text for a short Facebook Reel with the vibe \"{v['label']}\".\n"
            f"What to write: {v['brief']}\n\n"
            "The text appears one line at a time over a picture and soft music, with no voice. Rules:\n"
            "- It must meet The Quote Standard above: deep thought, simple words, understood on one read.\n"
            f"- 2 to 5 lines, each line at most 9 words, at most {MAX_WORDS} words in total. One idea only.\n"
            "- No emojis, no hashtags, no links, no exact years, no exclamation marks. "
            "Not a famous quote, and not attributed to anyone.\n"
            "- The last line is the strongest: the turn, the line people screenshot and send to someone.\n"
            f"- Do not repeat or closely echo these recent openings:\n{avoid or '- (none)'}\n"
            f"{feedback}\n"
            "Write 3 different options. For each, also write the Facebook caption: 1 or 2 short sentences (at most "
            "25 words) that add to the text without repeating it, and end with a gentle question that invites comments. "
            f"{CAPTION_TOPIC}\n"
            'Return JSON: {"options": [{"lines": ["...", "..."], "caption": "..."}]}'
        )
        out = call_json(prompt, primary_key="draft", temperature=0.9) or {}
        options, rejected = [], []
        for o in (out.get("options") or [])[:3]:
            if not isinstance(o, dict):
                continue
            lines = [str(x).strip().strip('"') for x in o.get("lines", []) if str(x).strip()]
            caption = (o.get("caption") or "").strip().strip('"')
            text = " ".join(lines)
            problems = []
            if not 2 <= len(lines) <= 6 or len(text.split()) > MAX_WORDS or any(len(x.split()) > 11 for x in lines):
                problems.append("wrong length")
            for part in (text, caption):
                ok, why = _style_ok(part) if part else (False, "empty")
                if not ok:
                    problems.append(why)
            if "#" in caption or not caption:
                problems.append("bad caption")
            if lines and any(difflib.SequenceMatcher(None, lines[0].lower(), h.lower()).ratio() > 0.8 for h in recent):
                problems.append("too close to a recent reel")
            if problems:
                rejected.append(f"{text[:60]!r}: {', '.join(problems)}")
            else:
                options.append({"lines": lines, "caption": caption})
        verdicts = judge([" ".join(o["lines"]) for o in options], _theme(vibe)) if options else []
        if verdicts is None:
            print(f"[Reels] {vibe}: the quote judge is unavailable; no unjudged text is used.")
            return None
        best = max((p for p in zip(verdicts, options) if p[0]["passed"]), key=lambda p: p[0]["average"], default=None)
        if best:
            print(f"[Reels] {vibe} text passed the standard ({best[0]['average']}).")
            return best[1]
        for verdict, o in zip(verdicts, options):
            rejected.append(f"{' '.join(o['lines'])!r}: below the standard ({verdict['average']}) - {verdict['reason']}")
        print(f"[Reels] {vibe} text attempt {attempt + 1} rejected:\n  " + "\n  ".join(rejected or ["no options"]))
        feedback = "\nThese earlier tries were rejected; do better:\n" + "\n".join(f"- {r}" for r in rejected[:6]) + "\n"
    return None


def write_quote_caption(q: Dict[str, Any]) -> str:
    """A short caption line for a classic quote, in the persona voice. Falls back to a fixed line."""
    try:
        from generate.llm import call_json
        prompt = (
            f"{_persona()}\n\nWrite the caption for a calm Facebook Reel that shows this quote:\n"
            f'"{q["text"]}"\n\n'
            "ONE short caption: 1 or 2 sentences, at most 28 words. Plain warm words, no "
            "emojis, no hashtags, no exclamation marks, no years, no quote marks, don't repeat the quote or name the "
            "author. End with a short, gentle question that invites comments. "
            f"{CAPTION_TOPIC}\n"
            'Return JSON: {"caption": "..."}')
        line = ((call_json(prompt, primary_key="draft", temperature=0.8) or {}).get("caption") or "").strip().strip('"')
        if line and _style_ok(line)[0] and len(line.split()) <= 35 and "#" not in line:
            return line
    except Exception as e:
        print(f"[Reels] Quote caption failed ({e}).")
    return random.choice([
        "Some sentences were written long before phones, and still know exactly how you feel. Which line stays with you?",
        "Our great-grandparents read these words by lamplight. We scroll past them at midnight. Do they still land?",
        "Old ink, modern problem. Read it twice. Who would you send this to?",
    ])


def add_youtube_seo(record: Dict[str, Any]) -> None:
    """Adds the YouTube title and search phrase, so the title is shown in Telegram before approval."""
    if CONFIG.get("youtube", {}).get("enabled", True):
        record.update(write_seo(record))


def build_hashtags(vibe: str, extra: List[str], quote: bool) -> List[str]:
    cap = REEL_CFG.get("caption", {})
    tags = list(cap.get("reach_hashtags", []))
    if quote:
        tags += list(cap.get("niche_hashtags", [])) + extra
    tags += VIBES.get(vibe, {}).get("hashtags", [])
    tags += CONFIG.get("caption", {}).get("brand_hashtags", [])
    seen, out = set(), []
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:int(cap.get("max_hashtags", 5))]


def pick_vibe_quote(vibe: str) -> Optional[Dict[str, Any]]:
    """An unused quote tagged for this vibe (data/quotes.yaml `vibes:`); untagged quotes are never used in reels.
    Up to 5 fresh ones are judged against the quote standard and the best passing one is used. The tagged
    library was hand-curated to the same standard, so if the judge is unavailable a random fresh one is used."""
    from generate.quote_standard import judge, MAX_WORDS
    used = set(used_quote_ids())
    fits = [q for q in load_reel_quotes() if vibe in (q.get("vibes") or []) and len(q["text"].split()) <= MAX_WORDS]
    fresh = [q for q in fits if q["id"] not in used]
    random.shuffle(fresh)
    # Lean on public-domain quotes (lower copyright risk); quotes without the field are the checked PD library.
    pd_pool = [q for q in fresh if q.get("public_domain", True)]
    if pd_pool and random.random() < float(REEL_CFG.get("public_domain_share", 0.7)):
        fresh = pd_pool
    batch = fresh[:5]
    if not batch:
        return None
    verdicts = judge([q["text"] for q in batch], _theme(vibe))
    if verdicts is None:
        return batch[0]
    best = max((p for p in zip(verdicts, batch) if p[0]["passed"]), key=lambda p: p[0]["average"], default=None)
    for verdict, q in zip(verdicts, batch):
        if not verdict["passed"]:
            print(f"[Reels] Quote {q['id']} below the standard ({verdict['average']}): {verdict['reason']}")
    return best[1] if best else None


# ---------------------------------------------------------------- build

def render_options(vibe: str, pace: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Renderer settings for one reel: the general ones, the vibe's pace, and how the narrator reads this vibe."""
    v = VIBES[vibe]
    return {**REEL_CFG.get("render", {}), **(v.get("pace", {}) if pace is None else pace),
            "voice_style": v.get("voice_style", "")}


def audio_note(info: Dict[str, Any], music: Optional[str]) -> str:
    """What the Telegram message says about the sound, so a reel that lost its voice is easy to spot."""
    track = os.path.splitext(os.path.basename(music))[0] if music else "no music"
    if not REEL_CFG.get("render", {}).get("narrate"):
        return f"music: {track}"
    return f"voice: {'on' if info.get('voice') else 'OFF (Gemini voice failed or hit its limit)'} · music: {track}"


def _store_video(post_id: str, out: str) -> Tuple[bool, Optional[str]]:
    """Uploads the video to R2. Returns (ok, key); the key is None when R2 isn't set up (local runs)."""
    from storage import r2
    if not r2.is_configured():
        return True, None
    try:
        return True, r2.upload(out, f"reels/{post_id}.mp4")
    except r2.R2LimitError as e:
        # Free-tier guard tripped: make no reel rather than risk any R2 charge.
        print(f"[Reels] {e} No reel made.")
        os.remove(out)
        from bot.telegram_bot import TelegramApprovalBot
        TelegramApprovalBot().notify(f"⚠️ Reel not made: {e} Nothing was uploaded, so nothing is charged.")
        return False, None


def load_letters() -> List[Dict[str, Any]]:
    """The page owner's letters (data/letters.yaml), in file order."""
    try:
        with open(_abs("data/letters.yaml"), encoding="utf-8") as f:
            return [x for x in (yaml.safe_load(f) or {}).get("letters", []) if x.get("to") and x.get("lines")]
    except OSError:
        return []


def next_letter() -> Optional[Dict[str, Any]]:
    """The next letter never made into a reel (rejected ones are not offered again), or None when all are
    used or today's share (reels.letters.per_day) is already made."""
    per_day = int((REEL_CFG.get("letters") or {}).get("per_day", 0))
    if per_day <= 0:
        return None
    with get_connection() as conn:
        made = {r["topic"] for r in conn.execute("SELECT topic FROM posts WHERE format = 'reel_letter'")}
        today = conn.execute("SELECT COUNT(*) FROM posts WHERE format = 'reel_letter' "
                             "AND date(created_at) = date('now')").fetchone()[0]
    if today >= per_day:
        return None
    return next((x for x in load_letters() if x["id"] not in made), None)


def generate_letter_reel(letter: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One "Sincerely Yours" letter, word for word, on its own picture. Waits for approval like any reel."""
    from storage import r2
    if os.getenv("GITHUB_ACTIONS") == "true" and not r2.is_configured():
        raise RuntimeError("R2 secrets are missing: reels can't be stored for the approval run.")
    cfg = REEL_CFG.get("letters") or {}
    vibe = (letter.get("vibes") or ["reflective"])[0]
    v = VIBES[vibe]
    number = int(letter["id"].rsplit("-", 1)[1])
    left = len(load_letters()) - 1 - [x["id"] for x in load_letters()].index(letter["id"])
    picture = letter.get("picture")
    if not picture or not os.path.exists(_abs(picture)):
        picture = pick_backgrounds(list(v.get("backgrounds", [])), 1, kind="illustration", vibe=vibe)[0]
    music = pick_music(vibe)
    post_id = f"post-{uuid.uuid4().hex[:8]}"
    out = _abs(os.path.join(REEL_CFG.get("output_dir", "data/rendered_reels"), f"reel_{post_id}.mp4"))
    info = render_letter_reel(letter, number, [_abs(picture)], out, music=_abs(music) if music else None,
                              options=render_options(vibe, cfg.get("pace") or {}))
    ok, media_key = _store_video(post_id, out)
    if not ok:
        return None
    caption = f"Letter No. {number}, for anyone who needs it.\n\n{cfg.get('question', '')}".strip()
    record = {
        "post_id": post_id, "seed_id": "letters", "candidate_id": letter["id"], "format": "reel_letter",
        "pillar": vibe, "topic": letter["id"], "selected_hook": letter["to"],
        "body": "\n".join([letter["to"]] + letter["lines"]),
        "source_line": f"Your letter No. {number} ({left} left after this) · {audio_note(info, music)}",
        "full_caption": f"{caption}\n\n{' '.join(build_hashtags(vibe, [], quote=False))}",
        "card_image_path": "", "reel_video_path": _rel(out), "media_type": "reel", "media_key": media_key,
        "bg_assets": picture, "status": "pending_approval",
    }
    add_youtube_seo(record)
    save_post(record)
    add_hook_to_history(letter["to"])
    print(f"[Reels] Created {post_id} [letter {number}] over {picture} ({info['seconds']}s); {left} letters left.")
    return record


def generate_reel(vibe: str) -> Optional[Dict[str, Any]]:
    from storage import r2
    if os.getenv("GITHUB_ACTIONS") == "true" and not r2.is_configured():
        raise RuntimeError("R2 secrets are missing: reels can't be stored for the approval run.")
    if vibe not in VIBES:
        raise ValueError(f"Unknown reel vibe '{vibe}'")

    quote, text = None, None
    pick = next_user_quote()  # the owner's own picks come first (a few a day), unjudged
    if pick and pick["vibes"][0] in VIBES:
        quote, vibe = pick, pick["vibes"][0]
        print(f"[Reels] Using your pick {pick['id']} ({vibe}).")
    elif random.random() < float(VIBES[vibe].get("quote_share", 0)):
        quote = pick_vibe_quote(vibe)
    if not quote:
        text = write_vibe_text(vibe)
        if not text:
            # Gemini failed: a calm classic quote instead of weak text, with music and pace to match it.
            vibe = random.choice(["reflective", "cozy"])
            quote = pick_vibe_quote(vibe) or pick_vibe_quote("cozy" if vibe == "reflective" else "reflective")
            if not quote:
                print("[Reels] No text and no unused quote; skipping this reel.")
                return None
            print(f"[Reels] Falling back to a classic quote ({vibe}).")

    v = VIBES[vibe]
    options = render_options(vibe)
    words = len((quote["text"] if quote else " ".join(text["lines"])).split())
    n = images_for_length(words, int(REEL_CFG.get("max_images", 3)))
    moods = list(v.get("backgrounds", []))
    images = pick_backgrounds(moods, n, vibe=vibe, quote_moods=(quote or {}).get("mood"))
    if quote and quote.get("backgrounds"):
        # Pictures chosen for this quote go first; the vibe's folders fill any gap.
        pinned = [p for p in quote["backgrounds"] if os.path.exists(_abs(p))]
        images = (pinned + [p for p in images if p not in pinned])[:max(n, 1)]
    music = pick_music(vibe)

    post_id = f"post-{uuid.uuid4().hex[:8]}"
    out = _abs(os.path.join(REEL_CFG.get("output_dir", "data/rendered_reels"), f"reel_{post_id}.mp4"))
    if quote:
        info = render_quote_reel(quote, [_abs(p) for p in images], out, music=_abs(music) if music else None,
                                 reveal=True, options=options)
    else:
        info = render_text_reel(text["lines"], [_abs(p) for p in images], out,
                                music=_abs(music) if music else None, options=options)
    used = images[:info.get("images", len(images))]

    ok, media_key = _store_video(post_id, out)
    if not ok:
        return None

    track = os.path.splitext(os.path.basename(music))[0] if music else "no music"
    if quote:
        # The caption never names the author: it doesn't show the quote itself (page owner, 2026-12-22).
        caption = write_quote_caption(quote)
        tags = build_hashtags(vibe, [], quote=True)
        hook, body, topic = quote["text"][:200], quote["text"], quote["id"]
        who = quote.get("author") or "no author shown"
        note = f"{'Your pick · ' if quote['id'].startswith('user-') else ''}{who}" + (
            f" — {quote['book']}" if quote.get("book") else "") + (f" ({quote['year']})" if quote.get("year") else "")
    else:
        caption = text["caption"]
        tags = build_hashtags(vibe, [], quote=False)
        hook, body = text["lines"][0], "\n".join(text["lines"])
        topic, note = f"vibe:{vibe}", "Original text"
    record = {
        "post_id": post_id,
        "seed_id": "quotes" if quote else f"vibe:{vibe}",
        "candidate_id": quote["id"] if quote else "",
        "format": f"reel_{vibe}",
        "pillar": vibe,
        "topic": topic,
        "selected_hook": hook,
        "body": body,
        "source_line": f"{note} · {v['label']} · {audio_note(info, music)}",
        "full_caption": f"{caption}\n\n{' '.join(tags)}",
        "card_image_path": "",
        "reel_video_path": _rel(out),
        "media_type": "reel",
        "media_key": media_key,
        "bg_assets": ",".join(used),
        "status": "pending_approval",
    }
    add_youtube_seo(record)
    save_post(record)
    add_hook_to_history(hook)
    print(f"[Reels] Created {post_id} [{vibe}] {'quote ' + quote['id'] if quote else 'new text'} "
          f"over {', '.join(used)} with {track} ({info['seconds']}s).")
    return record


def generate_quote_reel() -> Optional[Dict[str, Any]]:
    """Older format name: a calm classic-quote reel."""
    return generate_reel("reflective")
