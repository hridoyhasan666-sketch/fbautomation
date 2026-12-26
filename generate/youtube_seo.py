"""
YouTube title and description for a reel (publish/youtube.py uploads them).

YouTube search matches a video's title and description to what people type, so each reel is built around one
search phrase from config.yaml -> youtube.search_phrases (phrases YouTube itself suggests in its search box):
  - write_seo(): Gemini picks the phrase that truly fits the reel, the piece of its text that opens the title
    ("Love turns work into rest | Deep Quotes About Love"), so both the title and the description
    carry the phrase. It runs when the reel is made, so the title is shown in Telegram before approval;
  - fallback_seo(): the same parts without AI, for older reels or when Gemini fails.
The quote's author is never named (page owner, 2026-12-22). No #Shorts: YouTube goes by shape and length.
"""

import re
from typing import Any, Dict, List

from utils.config import CONFIG

YT_CFG = CONFIG.get("youtube", {})
HARD_LIMIT = 100  # YouTube refuses longer titles
SMALL_WORDS = {"about", "to", "on", "of", "for", "him", "her", "by", "that", "in", "and", "the", "or"}


def phrases_for(vibe: str) -> List[str]:
    phrases = YT_CFG.get("search_phrases", {})
    return phrases.get(vibe) or phrases.get("default") or ["deep quotes about life"]


def _title_case(phrase: str) -> str:
    return " ".join(w if i and w in SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(phrase.split()))


def _shorten(text: str, limit: int) -> str:
    """The whole text if it fits, else its opening clauses, else a cut at a word."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text.rstrip(".,;:")
    ends = [m.start() for m in re.finditer(r"[.,;:!?](?=\s)", text) if m.start() <= limit]
    if ends and len(text[:ends[-1]].split()) >= 4:
        return text[:ends[-1]]
    return text[:limit - 1].rsplit(" ", 1)[0].rstrip(".,;:-") + "…"


def fallback_seo(post: Dict[str, Any]) -> Dict[str, str]:
    if post.get("format") == "reel_letter":
        # "To the one who..." -> "A letter to the one who...": "a letter to" is what people search for.
        to = re.sub(r"^To\b", "to", (post.get("selected_hook") or "").strip()).rstrip("….")
        title = _shorten(f"A letter {to}", HARD_LIMIT)
        return {"yt_title": title, "yt_phrase": ""}
    phrase = phrases_for(post.get("pillar") or "")[0]
    label = _title_case(phrase)
    body = (post.get("body") or post.get("selected_hook") or "").strip().split("\n")[0]
    hook = _shorten(body, HARD_LIMIT - len(label) - 3)
    return {"yt_title": _title(hook, phrase) if hook else label,
            "yt_phrase": phrase}


def _whole_thought(body: str, hook: str) -> bool:
    """The hook is in the text word for word, starts a clause and ends where one ends."""
    words = re.findall(r"[\w'’-]+", hook)
    gap = r"[^\w'’\n]+"  # never across a line break: the lines of a reel are separate thoughts
    return bool(words) and bool(re.search(
        r"(?:^|[.,;:!?…—–\n-]\s*[\"“”]?)" + gap.join(map(re.escape, words)) + r"\s*(?:$|[.,;:!?…—–\n-])",
        body.strip(), re.I))


def _title(hook: str, phrase: str) -> str:
    return f"{hook} | {_title_case(phrase)}"


def _problem(hook: str, phrase: str, body: str) -> str:
    limit = HARD_LIMIT - len(phrase) - 3
    if len(hook.split()) < 3 or len(hook) > limit:
        return f"hook must be at least 3 words and at most {limit} characters"
    if not _whole_thought(body, hook):
        return "hook must be copied word for word and start and end at punctuation or a line break in the text"
    return ""


def write_seo_batch(items: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """{"yt_title", "yt_phrase"} for each reel, in one Gemini request. Whatever fails twice gets the
    plain version. Letters keep the owner's words, so they never go to Gemini."""
    done = {i: fallback_seo(p) for i, p in enumerate(items) if p.get("format") == "reel_letter"}
    notes: Dict[int, str] = {}
    limit = int(YT_CFG.get("hook_max_chars", 70))
    try:
        from generate.llm import call_json
        for _ in range(2):
            todo = [i for i in range(len(items)) if i not in done]
            if not todo:
                break
            texts = "\n\n".join(
                f"[{i}] {' / '.join((items[i].get('body') or '').split(chr(10)))}\n"
                f"    phrases: {'; '.join(phrases_for(items[i].get('pillar') or ''))}"
                + (f"\n    your last try was rejected: {notes[i]}" if i in notes else "") for i in todo)
            out = call_json(
                "Each numbered text below is shown in its own calm YouTube Short (/ marks a line break). Under it are phrases "
                "people type into YouTube search. For every text give:\n"
                "1. phrase: the ONE listed phrase that most truthfully describes the text.\n"
                f"2. hook: the start of the video's title, at most {limit} characters, copied word for word from the "
                "text as one unbroken piece that starts and ends at the text's own punctuation or line breaks. Take the whole text if "
                "it fits; otherwise the shortest strong piece that is a complete thought and keeps the meaning.\n"
                "\n"
                f"{texts}\n\n"
                'Return JSON: {"items": [{"n": 0, "phrase": "...", "hook": "..."}]}',
                primary_key="draft", temperature=0.6)
            for o in (out.get("items") if isinstance(out, dict) else None) or []:
                i = o.get("n") if isinstance(o, dict) else None
                if i not in todo or i in done:
                    continue
                post = items[i]
                phrase = str(o.get("phrase") or "").strip().lower()
                hook = str(o.get("hook") or "").strip().strip('"').rstrip(".,;: ")
                why = (_problem(hook, phrase, post.get("body") or "")
                       if phrase in phrases_for(post.get("pillar") or "") else "phrase not on the list")
                if why:
                    notes[i] = why
                    print(f"[YouTube SEO] {hook!r} rejected: {why}")
                else:
                    done[i] = {"yt_title": _title(hook[:1].upper() + hook[1:], phrase), "yt_phrase": phrase}
    except Exception as e:
        print(f"[YouTube SEO] Gemini failed ({e}); using plain titles.")
    return [done.get(i) or fallback_seo(p) for i, p in enumerate(items)]


def write_seo(post: Dict[str, Any]) -> Dict[str, str]:
    return write_seo_batch([post])[0]


def build_snippet(post: Dict[str, Any]) -> Dict[str, Any]:
    """The YouTube snippet: title, description, tags, category and language."""
    seo = post if post.get("yt_title") else fallback_seo(post)
    phrase = seo.get("yt_phrase") or ""
    vibe = post.get("pillar") or ""
    caption = re.sub(r"#\w+", "", post.get("full_caption") or "").strip()
    hashtags = (CONFIG.get("reel_vibes", {}).get(vibe, {}).get("hashtags") or [])[:int(YT_CFG.get("max_hashtags", 3))]
    # The text on screen comes first: it is what people search for and see, and makes every description different.
    parts = [(post.get("body") or "").strip(), caption,
             f"{phrase[:1].upper()}{phrase[1:]}, set to quiet music." if phrase else "A letter from Sincerely Yours.",
             " ".join(hashtags)]
    description = re.sub(r"[<>]", "", "\n\n".join(p for p in parts if p)).replace("\ufffd", "")
    return {
        "title": re.sub(r"[<>]", "", seo["yt_title"])[:HARD_LIMIT],
        "description": description[:4900],
        # Tags hardly matter on YouTube except for misspellings, such as the channel's own name.
        "tags": list(dict.fromkeys(phrases_for(vibe) + list(YT_CFG.get("channel_tags", []))))[:15],
        "categoryId": str(YT_CFG.get("category_id", 22)),
        "defaultLanguage": YT_CFG.get("language", "en"),
        "defaultAudioLanguage": YT_CFG.get("language", "en"),
    }
