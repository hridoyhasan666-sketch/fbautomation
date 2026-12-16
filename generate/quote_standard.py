"""
The quote standard (prompts/quote_standard.md): what every reel line must meet before it is chosen.
judge() scores candidates with Gemini; the pass/fail decision is made here, from the scores, not by the model.
"""

import os
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STANDARD_PATH = os.path.join(BASE_DIR, "prompts", "quote_standard.md")

CRITERIA = {
    "clear_first_read": "a tired reader understands it fully on ONE read, no re-reading",
    "simple_words": "everyday English; no obscure, old-fashioned or academic words; no tangled metaphor",
    "depth": "says a real truth about people, love or life; for the extra lanes (tender love, comfort, family, "
             "gratitude, wit) honest feeling, warmth or recognition counts as depth; never empty or a random observation",
    "feeling": "makes the reader feel something or reflect: 'I've felt this but never put it into words'",
    "freshness": "not a tired cliche, not forced humor, not generic motivation, not melodrama",
    "on_theme": "clearly about one of the five themes or one of the extra lanes",
}
MIN_EACH = 7       # every criterion must score at least this...
MIN_AVERAGE = 8.0  # ...and the average at least this
MAX_WORDS = 29     # hard limit on quote length (page owner, 2026-12-16)


def standard() -> str:
    with open(STANDARD_PATH, encoding="utf-8") as f:
        return f.read()


def judge(texts: List[str], theme: str = "") -> Optional[List[Dict[str, Any]]]:
    """Score each text (1-10 per criterion). Returns one verdict per text, in order:
    {"passed": bool, "average": float, "scores": {...}, "reason": str}. None if Gemini is unavailable."""
    if not texts:
        return []
    if any(len(t.split()) > MAX_WORDS for t in texts):
        raise ValueError(f"judge() takes only quotes of at most {MAX_WORDS} words; filter them first.")
    from generate.llm import call_json
    listed = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
    crit = "\n".join(f'- "{k}": {v}' for k, v in CRITERIA.items())
    prompt = (
        "You are a strict quote curator and editor. Judge each candidate against this standard.\n\n"
        f"{standard()}\n\n"
        + (f"This reel is meant for: {theme}\n\n" if theme else "")
        + f"Candidates:\n{listed}\n\n"
        f"Score every candidate 1-10 on each criterion:\n{crit}\n"
        "Be strict: an average line scores 6. Score 9-10 only for lines people would save and send to someone.\n"
        'Return JSON: {"verdicts": [{"n": 1, "scores": {"clear_first_read": 0, "simple_words": 0, "depth": 0, '
        '"feeling": 0, "freshness": 0, "on_theme": 0}, "reason": "one short sentence"}]}'
    )
    out = call_json(prompt, primary_key="judge", temperature=0.2)
    if not isinstance(out, dict) or not isinstance(out.get("verdicts"), list):
        return None
    by_n = {}
    for v in out["verdicts"]:
        try:
            by_n[int(v.get("n"))] = v
        except (TypeError, ValueError):
            continue
    results = []
    for i in range(len(texts)):
        v = by_n.get(i + 1) or {}
        scores = {}
        for k in CRITERIA:
            try:
                scores[k] = float((v.get("scores") or {}).get(k, 0))
            except (TypeError, ValueError):
                scores[k] = 0.0
        avg = sum(scores.values()) / len(scores)
        results.append({
            "passed": min(scores.values()) >= MIN_EACH and avg >= MIN_AVERAGE,
            "average": round(avg, 2),
            "scores": scores,
            "reason": str(v.get("reason", "")).strip() or "no verdict",
        })
    return results
