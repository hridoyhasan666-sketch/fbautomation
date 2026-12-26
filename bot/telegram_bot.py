"""
Telegram Approvals Bot.
Sends each new post (card + exact Facebook caption) to your phone with [Approve] [Reject] buttons.
Only your TELEGRAM_ADMIN_CHAT_ID can press them.

- `deliver`: sends posts not yet delivered (each post is sent once).
- `poll`:    processes button presses once and exits (used by GitHub Actions).
- `bot`:     long-polling loop for running on your own machine.
"""

import html
import os
import time
import requests
from typing import Optional, Dict, Any
from utils.config import TELEGRAM_BOT_TOKEN, TELEGRAM_ADMIN_CHAT_ID
from db.database import (get_pending_delivery_posts, update_post_status, get_post_status, set_telegram_message_id,
                         set_telegram_video_id, get_reels_to_clean_up, mark_telegram_cleaned)
from render.card import resolve_path

TELEGRAM_API_BASE = "https://api.telegram.org/bot"


class TelegramApprovalBot:
    def __init__(self, token: Optional[str] = None, admin_chat_id: Optional[str] = None):
        self.token = token or TELEGRAM_BOT_TOKEN
        self.admin_chat_id = str(admin_chat_id or TELEGRAM_ADMIN_CHAT_ID)
        self.base_url = f"{TELEGRAM_API_BASE}{self.token}" if self.token else ""

    def is_configured(self) -> bool:
        return bool(self.token and self.admin_chat_id)

    def _api(self, method: str, **kwargs) -> Dict[str, Any]:
        try:
            return requests.post(f"{self.base_url}/{method}", timeout=30, **kwargs).json()
        except Exception as e:
            print(f"[Bot] Telegram {method} error: {e}")
            return {"ok": False}

    def send_post_for_approval(self, post: Dict[str, Any]) -> bool:
        post_id = post["post_id"]
        label = f"[{post['format']}] {post.get('topic') or ''}"[:1000]
        if post.get("media_type") == "reel":
            if not self._send_reel(post, label):
                print(f"[Bot] Could not send the video for {post_id}; not delivering it yet.")
                return False
        else:
            card = resolve_path(post.get("card_image_path") or "")
            try:
                with open(card, "rb") as photo:
                    self._api("sendPhoto", data={"chat_id": self.admin_chat_id, "caption": label},
                              files={"photo": photo})
            except OSError:
                pass

        answer = (f"🔒 <b>Details (only you see this):</b> {html.escape(post['source_line'])}\n"
                  if post.get("source_line") else "")
        if post.get("yt_title"):
            answer += f"▶️ <b>YouTube title:</b> {html.escape(post['yt_title'])}\n"
        text = (f"{html.escape(post.get('full_caption', ''))}\n\n{answer}"
                f"<i>{html.escape(post['format'])} · {html.escape(post.get('pillar', ''))}</i>\n"
                f"<i>Tap once - it is applied instantly and you will get the Facebook time in ~1 minute"
                f"{' (reels also go to YouTube Shorts at the same time)' if post.get('media_type') == 'reel' else ''}.</i>\n"
                f"<code>{post_id}</code>")
        res = self._api("sendMessage", json={
            "chat_id": self.admin_chat_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": [[
                {"text": "✅ Approve", "callback_data": f"approve:{post_id}"},
                {"text": "❌ Reject", "callback_data": f"reject:{post_id}"},
            ]]},
        })
        if res.get("ok"):
            set_telegram_message_id(post_id, res["result"]["message_id"])
            print(f"[Bot] Delivered {post_id}.")
            return True
        print(f"[Bot] Delivery failed for {post_id}: {res}")
        return False

    def _send_reel(self, post: Dict[str, Any], label: str) -> bool:
        """Uploads the reel MP4 (bots may send up to 50 MB); falls back to an R2 link if the file isn't here."""
        common = {"chat_id": self.admin_chat_id, "caption": label, "supports_streaming": "true",
                  "width": "1080", "height": "1920"}
        path = resolve_path(post.get("reel_video_path") or "")
        res = {"ok": False, "description": "no local file and no R2 key"}
        if path and os.path.exists(path):
            for attempt in (1, 2):
                try:
                    with open(path, "rb") as video:
                        res = requests.post(f"{self.base_url}/sendVideo", data=common,
                                            files={"video": video}, timeout=(15, 300)).json()
                except Exception as e:
                    res = {"ok": False, "description": f"upload error: {e}"}
                if res.get("ok"):
                    break
                print(f"[Bot] Video upload attempt {attempt} failed for {post['post_id']}: {res}")
                time.sleep(5)
        if not res.get("ok") and post.get("media_key"):
            # Telegram fetches the file from R2 itself, so no upload from this machine is needed.
            from storage import r2
            try:
                res = self._api("sendVideo", data={**common, "video": r2.presigned_url(post["media_key"])})
            except r2.R2LimitError as e:
                res = {"ok": False, "description": str(e)}
        if not res.get("ok"):
            print(f"[Bot] sendVideo failed for {post['post_id']}: {res}")
            return False
        set_telegram_video_id(post["post_id"], res["result"]["message_id"])
        return True

    def clean_up_posted_reels(self) -> int:
        """Deletes the video and text messages of reels that are on both Facebook and YouTube."""
        if not self.is_configured():
            return 0
        cleaned = 0
        for p in get_reels_to_clean_up():
            res = self._api("deleteMessages", json={
                "chat_id": self.admin_chat_id,
                "message_ids": [int(p["telegram_video_id"]), int(p["telegram_message_id"])]})
            if res.get("ok"):
                mark_telegram_cleaned(p["post_id"])
                cleaned += 1
            else:
                print(f"[Bot] Could not delete the messages of {p['post_id']}: {res.get('description')}")
        if cleaned:
            print(f"[Bot] Removed {cleaned} posted reel(s) from the Telegram chat.")
        return cleaned

    def deliver_all_pending(self) -> int:
        if not self.is_configured():
            print("[Bot] Telegram not configured.")
            return 0
        delivered = 0
        for p in get_pending_delivery_posts():
            if self.send_post_for_approval(p):
                delivered += 1
                time.sleep(1.0)
        return delivered

    def handle_callback_query(self, query: Dict[str, Any]):
        if str(query.get("from", {}).get("id")) != self.admin_chat_id:
            print("[Bot] Ignored callback from unauthorised user.")
            return

        action, _, post_id = query.get("data", "").partition(":")
        current = get_post_status(post_id)
        if current is None:
            note = "Post not found."
        elif current != "pending_approval":
            note = f"Already {current}."
        elif action == "approve":
            update_post_status(post_id, "approved")
            note = "Approved - it will be scheduled at the next free random slot."
        elif action in ("reject", "rewrite"):
            update_post_status(post_id, "rejected")
            note = "Rejected."
        else:
            note = "Unknown action."

        self._api("answerCallbackQuery", json={"callback_query_id": query.get("id"), "text": note[:190]})
        msg = query.get("message", {})
        if msg.get("message_id"):
            self._api("editMessageText", json={
                "chat_id": self.admin_chat_id,
                "message_id": msg["message_id"],
                "text": f"{msg.get('text', '')}\n\nSTATUS: {note}"[:4096],
            })
        print(f"[Bot] {post_id}: {note}")

    def process_updates_once(self, offset: int = 0, wait: int = 0) -> int:
        """Handles all queued button presses. Returns the next offset."""
        try:
            resp = requests.get(f"{self.base_url}/getUpdates",
                                params={"offset": offset, "timeout": wait,
                                        "allowed_updates": '["callback_query"]'},
                                timeout=wait + 15).json()
        except Exception as e:
            print(f"[Bot] getUpdates error: {e}")
            return offset
        if not resp.get("ok"):
            print(f"[Bot] getUpdates failed: {resp.get('error_code')} {resp.get('description')}")
            return offset
        if resp.get("result"):
            print(f"[Bot] Received {len(resp['result'])} update(s).")
        for u in resp.get("result", []):
            offset = u["update_id"] + 1
            if "callback_query" in u:
                self.handle_callback_query(u["callback_query"])
        return offset

    def poll_once(self) -> None:
        if not self.is_configured():
            print("[Bot] Telegram not configured.")
            return
        me = self._api("getMe").get("result", {})
        hook = self._api("getWebhookInfo").get("result", {})
        print(f"[Bot] Polling as @{me.get('username')}; webhook={'set' if hook.get('url') else 'none'}; "
              f"pending={hook.get('pending_update_count')}")
        if hook.get("url"):
            # The Cloudflare Worker (worker/) receives taps instantly and triggers approve.yml.
            print("[Bot] Webhook active - taps are handled instantly by the worker; skipping poll.")
            return
        offset = self.process_updates_once()
        # Confirm processed updates so Telegram doesn't resend them next time.
        if offset:
            self.process_updates_once(offset)

    def notify(self, text: str) -> None:
        if self.is_configured():
            self._api("sendMessage", json={"chat_id": self.admin_chat_id, "text": text[:4096]})

    def apply_decision(self, action: str, post_id: str) -> None:
        """Called by approve.yml after the Cloudflare Worker has already acknowledged the tap."""
        current = get_post_status(post_id)
        if current is None:
            msg = f"{post_id}: post not found."
        elif current != "pending_approval":
            msg = f"{post_id}: already {current}, nothing changed."
        elif action == "approve":
            update_post_status(post_id, "approved")
            msg = ""
        elif action in ("reject", "rewrite"):
            update_post_status(post_id, "rejected")
            msg = f"{post_id}: rejected."
        else:
            msg = f"{post_id}: unknown action '{action}'."
        print(f"[Bot] apply {action} {post_id} (was {current}) {msg}")
        if msg:
            self.notify(msg)

    def run_polling(self):
        if not self.is_configured():
            print("[Bot] Telegram not configured.")
            return
        print(f"[Bot] Polling for button presses (admin {self.admin_chat_id})...")
        offset = 0
        while True:
            try:
                offset = self.process_updates_once(offset, wait=20)
            except KeyboardInterrupt:
                print("\n[Bot] Stopped.")
                break
