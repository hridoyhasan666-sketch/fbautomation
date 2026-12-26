"""
Gives reels already on YouTube the new titles and descriptions (generate/youtube_seo.py).

    python -m ops.youtube_seo_update            # writes and shows the new titles, changes nothing on YouTube
    python -m ops.youtube_seo_update --apply    # puts exactly those titles on YouTube

The first run saves its plan (with the old titles and descriptions, as a backup) in
data/youtube_seo_plan.json, which you can edit before --apply. Applying needs a login with permission to edit
videos: run python -m ops.youtube_auth again if yours is older than 2026-12-26.
Only reels made by this system are touched. Each update costs 50 of the 10,000 daily quota units.
"""

import json
import os
import sys

import requests

from db.database import get_connection
from generate.youtube_seo import build_snippet, write_seo_batch
from publish.youtube import YouTubePublisher
from utils.config import CONFIG

API = "https://www.googleapis.com/youtube/v3/videos"
PLAN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "youtube_seo_plan.json")
KEYS = ("title", "description", "tags", "categoryId", "defaultLanguage", "defaultAudioLanguage")


def live_snippets(ids, headers):
    out = {}
    for i in range(0, len(ids), 50):
        r = requests.get(API, headers=headers, timeout=30, params={"part": "snippet", "id": ",".join(ids[i:i + 50])})
        r.raise_for_status()
        out.update({v["id"]: v["snippet"] for v in r.json().get("items", [])})
    return out


def make_plan(headers):
    with get_connection() as conn:
        posts = [dict(r) for r in conn.execute(
            "SELECT * FROM posts WHERE yt_video_id IS NOT NULL ORDER BY scheduled_publish_time")]
    live = live_snippets([p["yt_video_id"] for p in posts], headers)
    posts = [p for p in posts if p["yt_video_id"] in live]  # the rest were deleted on YouTube
    todo = [p for p in posts if not p.get("yt_title")]
    for p, seo in zip(todo, write_seo_batch(todo)):
        p.update(seo)
    plan = []
    for p in posts:
        old, new = live[p["yt_video_id"]], build_snippet(p)
        plan.append({"video_id": p["yt_video_id"], "old": {k: old[k] for k in KEYS if k in old}, "new": new})
        print(f"{p['yt_video_id']}\n   old: {old['title']}\n   new: {new['title']}")
    with open(PLAN, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    print(f"\n{len(plan)} videos planned in {PLAN}. Nothing changed on YouTube. Run again with --apply to do it.")


def apply_plan(headers):
    if not os.path.exists(PLAN):
        raise SystemExit("No plan yet: run without --apply first.")
    with open(PLAN, encoding="utf-8") as f:
        plan = json.load(f)
    live = live_snippets([x["video_id"] for x in plan], headers)
    done = 0
    for x in plan:
        now = live.get(x["video_id"])
        if not now or now["title"] == x["new"]["title"]:
            continue
        if now["title"] != x["old"]["title"]:
            print(f"{x['video_id']}: title was changed on YouTube since the plan was made, skipped.")
            continue
        # A snippet update clears whatever is left out, so the full snippet is always sent.
        r = requests.put(API, headers=headers, timeout=30, params={"part": "snippet"},
                         json={"id": x["video_id"], "snippet": x["new"]})
        if r.status_code == 403 and "insufficient" in r.text.lower():
            raise SystemExit("This YouTube login may only upload. Run python -m ops.youtube_auth, put the new token "
                             "in .env and in the YOUTUBE_REFRESH_TOKEN GitHub secret, then try again.")
        if r.status_code != 200:
            print(f"{x['video_id']}: failed ({r.status_code}) {r.text[:300]}")
            continue
        done += 1
        print(f"{x['video_id']}: {x['new']['title']}")
    print(f"Updated {done} videos.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    token = YouTubePublisher()._access_token()
    if not token:
        raise SystemExit(1)
    headers = {"Authorization": f"Bearer {token}"}
    apply_plan(headers) if "--apply" in sys.argv else make_plan(headers)


if __name__ == "__main__":
    main()
