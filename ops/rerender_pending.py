"""
Re-renders reels still waiting for approval with the current settings (music, captions), keeping each
reel's text and caption. With --repick-paintings, only reels made entirely of classic paintings are re-made,
on fresh illustrations; otherwise every waiting reel is re-made on its own pictures. The new video replaces the old one in R2 under the same key; the old
Telegram message is marked as replaced (buttons removed) and the new version is sent for approval.

Run by .github/workflows/rerender-pending.yml.
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
from bot.telegram_bot import TelegramApprovalBot  # noqa: E402
from db.database import get_connection  # noqa: E402
from generate.quotes import load_reel_quotes  # noqa: E402
from generate.reels import REEL_CFG, VIBES, _abs, painting_paths, pick_backgrounds, pick_music  # noqa: E402
from render.quote_reel import render_quote_reel, render_text_reel  # noqa: E402
from storage import r2  # noqa: E402


def pending_reels():
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM posts WHERE status = 'pending_approval' AND media_type = 'reel' ORDER BY created_at")]


def main() -> None:
    bot = TelegramApprovalBot()
    quotes = {q["id"]: q for q in load_reel_quotes()}
    repick = "--repick-paintings" in sys.argv
    paintings = painting_paths()
    posts = pending_reels()
    print(f"[Rerender] {len(posts)} reels waiting for approval.")
    done = 0
    for p in posts:
        vibe = p["format"].replace("reel_", "", 1)
        if vibe not in VIBES:
            print(f"[Rerender] {p['post_id']}: unknown vibe {vibe}, skipped.")
            continue
        bg = [b for b in (p.get("bg_assets") or "").split(",") if b]
        quote = quotes.get(p.get("candidate_id")) if p["seed_id"] == "quotes" else None
        if repick:
            if not bg or not all(b in paintings for b in bg):
                continue
            bg = pick_backgrounds(list(VIBES[vibe].get("backgrounds", [])), max(1, len(bg)), kind="illustration",
                                  vibe=vibe, quote_moods=(quote or {}).get("mood"))
            if all(b in paintings for b in bg):
                print(f"[Rerender] {p['post_id']}: no illustrations for its moods yet, skipped.")
                continue
        images = [_abs(b) for b in bg]
        if not images or not all(os.path.exists(i) for i in images):
            print(f"[Rerender] {p['post_id']}: pictures missing, skipped.")
            continue
        music = pick_music(vibe)
        options = {**REEL_CFG.get("render", {}), **VIBES[vibe].get("pace", {})}
        out = _abs(p["reel_video_path"])
        os.makedirs(os.path.dirname(out), exist_ok=True)
        try:
            if quote:
                render_quote_reel(quote, images, out, music=_abs(music) if music else None,
                                  reveal=True, options=options)
            else:
                render_text_reel(p["body"].split("\n"), images, out, music=_abs(music) if music else None,
                                 options=options)
        except Exception as e:
            print(f"[Rerender] {p['post_id']}: render failed: {e}")
            continue

        if p.get("media_key") and r2.is_configured():
            try:
                r2.upload(out, p["media_key"])
            except r2.R2LimitError as e:
                print(f"[Rerender] {e} Stopping; nothing more is uploaded.")
                bot.notify(f"⚠️ Re-render stopped: {e}")
                break

        track = os.path.splitext(os.path.basename(music))[0] if music else "no music"
        source_line = p["source_line"].rsplit("music: ", 1)[0] + f"music: {track}"
        with get_connection() as conn:
            conn.execute("UPDATE posts SET source_line = ?, bg_assets = ? WHERE post_id = ?",
                         (source_line, ",".join(bg), p["post_id"]))
        p["source_line"] = source_line

        if p.get("telegram_message_id"):
            bot._api("editMessageText", json={
                "chat_id": bot.admin_chat_id, "message_id": int(p["telegram_message_id"]),
                "text": f"♻️ {p['post_id']} was replaced by a new version (sent below)."})
        if bot.send_post_for_approval(p):
            done += 1
    print(f"[Rerender] Re-sent {done} reels.")


if __name__ == "__main__":
    main()
