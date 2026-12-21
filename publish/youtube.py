"""
YouTube Shorts publisher.

The one Telegram approval covers both platforms: once a reel is scheduled on Facebook,
the same MP4 is uploaded to YouTube as a Short, set to go public at the same minute
(privacyStatus=private + publishAt). Image cards are not sent: YouTube only takes video.

It runs as its own step after the Facebook scheduler, so a YouTube problem never blocks Facebook.
Auth is an OAuth refresh token for the channel (make one with: python -m ops.youtube_auth).
"""

import json
import os
import re
import tempfile
import requests
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from utils.config import CONFIG, get_env
from db.database import get_connection
from render.card import resolve_path

YT_CFG = CONFIG.get("youtube", {})
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"

# Facebook-only tags that make no sense on YouTube.
FB_TAGS = {"#reels", "#fbreels", "#facebookreels", "#reelsfb"}


def youtube_title(post: Dict[str, Any]) -> str:
    text = (post.get("selected_hook") or post.get("topic") or "").strip()
    text = re.sub(r"[<>]", "", text)
    suffix = " #Shorts"
    limit = 100 - len(suffix)
    if len(text) > limit:
        text = text[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return (text or "Sincerely Yours") + suffix


def youtube_description(post: Dict[str, Any]) -> str:
    caption = post.get("full_caption", "")
    text = re.sub(r"#\w+", lambda m: "" if m.group(0).lower() in FB_TAGS else m.group(0), caption)
    text = re.sub(r"[<>]", "", re.sub(r"[ \t]{2,}", " ", text)).replace("\ufffd", "")
    text = "\n".join(line.strip() for line in text.splitlines()).strip()
    if "#shorts" not in text.lower():
        text += " #shorts"
    return text[:4900]


def youtube_tags(description: str) -> List[str]:
    tags = [t.lstrip("#") for t in re.findall(r"#\w+", description)]
    return list(dict.fromkeys(tags))[:15]


class YouTubePublisher:
    def __init__(self):
        self.client_id = get_env("YOUTUBE_CLIENT_ID")
        self.client_secret = get_env("YOUTUBE_CLIENT_SECRET")
        self.refresh_token = get_env("YOUTUBE_REFRESH_TOKEN")

    def is_configured(self) -> bool:
        return bool(YT_CFG.get("enabled", True) and self.client_id and self.client_secret and self.refresh_token)

    def _access_token(self) -> Optional[str]:
        try:
            data = requests.post(TOKEN_URL, data={
                "client_id": self.client_id, "client_secret": self.client_secret,
                "refresh_token": self.refresh_token, "grant_type": "refresh_token"}, timeout=30).json()
        except Exception as e:
            print(f"[YouTube] Token request failed: {e}")
            return None
        if "access_token" not in data:
            print(f"[YouTube] Could not refresh the access token: {data}")
            if data.get("error") == "invalid_grant":
                self._notify("⚠️ YouTube login expired or was revoked. Run `python -m ops.youtube_auth` "
                             "again and update the YOUTUBE_REFRESH_TOKEN secret.")
            return None
        return data["access_token"]

    @staticmethod
    def _notify(text: str):
        try:
            from bot.telegram_bot import TelegramApprovalBot
            TelegramApprovalBot().notify(text)
        except Exception as e:
            print(f"[YouTube] Telegram notify failed: {e}")

    def _video_file(self, post: Dict[str, Any]) -> Optional[str]:
        """Local render if this runner has it, else one download from R2 (counted by the budget guard)."""
        local = resolve_path(post.get("reel_video_path") or "")
        if local and os.path.exists(local):
            return local
        if post.get("media_key"):
            from storage import r2
            if r2.is_configured():
                return r2.download(post["media_key"], os.path.join(tempfile.gettempdir(), f"yt_{post['post_id']}.mp4"))
        return None

    def upload(self, post: Dict[str, Any], token: str) -> Optional[str]:
        path = self._video_file(post)
        if not path:
            print(f"[YouTube] No video file for {post['post_id']} (not on disk, not in R2).")
            return None

        status: Dict[str, Any] = {"selfDeclaredMadeForKids": False, "embeddable": True}
        ts = int(post.get("scheduled_publish_time") or 0)
        if ts and datetime.fromtimestamp(ts, timezone.utc) > datetime.now(timezone.utc) + timedelta(minutes=15):
            status["privacyStatus"] = "private"
            status["publishAt"] = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        else:
            status["privacyStatus"] = "public"  # Facebook time has (nearly) passed: go live now.

        description = youtube_description(post)
        meta = {
            "snippet": {"title": youtube_title(post), "description": description, "tags": youtube_tags(description),
                        "categoryId": str(YT_CFG.get("category_id", 22))},
            "status": status,
        }
        size = os.path.getsize(path)
        try:
            start = requests.post(UPLOAD_URL, timeout=30, data=json.dumps(meta), headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
            if start.status_code != 200 or "Location" not in start.headers:
                print(f"[YouTube] Upload could not start for {post['post_id']}: {start.status_code} {start.text[:400]}")
                return None
            with open(path, "rb") as f:
                up = requests.put(start.headers["Location"], data=f, timeout=(15, 600), headers={
                    "Authorization": f"Bearer {token}", "Content-Type": "video/mp4", "Content-Length": str(size)})
            data = up.json()
        except Exception as e:
            print(f"[YouTube] Network error uploading {post['post_id']}: {e}")
            return None
        if up.status_code not in (200, 201) or not data.get("id"):
            print(f"[YouTube] Upload failed for {post['post_id']}: {up.status_code} {str(data)[:400]}")
            return None
        return data["id"]

    def run_job(self) -> int:
        """Uploads every Facebook-scheduled reel that is not on YouTube yet. Returns how many were sent."""
        if not self.is_configured():
            print("[YouTube] Not configured; skipping.")
            return 0
        per_day = int(YT_CFG.get("uploads_per_day", 6))
        max_attempts = int(YT_CFG.get("max_attempts", 3))
        # Only reels whose Facebook time is still ahead (or just passed): never a backlog of old posts.
        cutoff = int((datetime.now(timezone.utc) - timedelta(hours=6)).timestamp())
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with get_connection() as conn:
            done_today = conn.execute("SELECT COUNT(*) FROM posts WHERE substr(yt_uploaded_at, 1, 10) = ?",
                                      (today,)).fetchone()[0]
            posts = [dict(r) for r in conn.execute(
                "SELECT * FROM posts WHERE media_type = 'reel' AND status IN ('scheduled', 'published') "
                "AND yt_video_id IS NULL AND COALESCE(yt_attempts, 0) < ? AND scheduled_publish_time >= ? "
                "ORDER BY scheduled_publish_time ASC", (max_attempts, cutoff)).fetchall()]
        if not posts:
            print("[YouTube] Nothing waiting.")
            return 0
        room = per_day - done_today
        if room <= 0:
            print(f"[YouTube] Daily cap of {per_day} uploads reached; the rest go tomorrow.")
            return 0

        token = self._access_token()
        if not token:
            return 0
        sent = 0
        for p in posts[:room]:
            video_id = self.upload(p, token)
            with get_connection() as conn:
                if video_id:
                    conn.execute("UPDATE posts SET yt_video_id = ?, yt_uploaded_at = ? WHERE post_id = ?",
                                 (video_id, datetime.now(timezone.utc).isoformat(), p["post_id"]))
                else:
                    conn.execute("UPDATE posts SET yt_attempts = COALESCE(yt_attempts, 0) + 1 WHERE post_id = ?",
                                 (p["post_id"],))
            if video_id:
                sent += 1
                ts = int(p.get("scheduled_publish_time") or 0)
                when = datetime.fromtimestamp(ts, timezone.utc).strftime("%a %d %b, %H:%M UTC") if ts else "now"
                print(f"[YouTube] Uploaded {p['post_id']} as {video_id}, goes public {when}.")
                self._notify(f"▶️ {p['post_id']} is scheduled on YouTube Shorts for {when}.\n"
                             f"https://youtube.com/shorts/{video_id}")
            elif (p.get("yt_attempts") or 0) + 1 >= max_attempts:
                self._notify(f"⚠️ {p['post_id']} could not be uploaded to YouTube after {max_attempts} tries. "
                             f"Facebook is unaffected.")
        return sent
