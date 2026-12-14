"""
Voice audition: renders the same quote as a short reel once per Kokoro male voice (current captions,
illustration backgrounds, calm music) and sends each video to the admin Telegram chat, labelled with
its voice name, so a voice can be picked by ear. Creates no posts.

Run by .github/workflows/voice-samples.yml (needs the Kokoro model in models/kokoro/).
"""
import os
import sys
import tempfile
import time

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
from generate.reels import REEL_CFG, VIBES, _abs, list_backgrounds, painting_paths, pick_music  # noqa: E402
from render.quote_reel import render_quote_reel  # noqa: E402

# Male Kokoro voices not yet rejected (bm_george and am_michael were; am_santa is a novelty voice).
VOICES = ["bm_lewis", "bm_fable", "bm_daniel", "am_onyx", "am_fenrir",
          "am_adam", "am_echo", "am_eric", "am_liam", "am_puck"]
QUOTE = {"text": "If you shed tears when you miss the sun, you also miss the stars.",
         "author": "Rabindranath Tagore", "book": "Stray Birds"}


def main() -> None:
    token, chat = os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_ADMIN_CHAT_ID"]
    voices = sys.argv[1].split(",") if len(sys.argv) > 1 and sys.argv[1] else VOICES
    speed = float(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else 0.8
    api = f"https://api.telegram.org/bot{token}"

    paintings = painting_paths()
    illustrations = [p for p in list_backgrounds() if p not in paintings] or list_backgrounds()
    music = pick_music("reflective")
    options = {**REEL_CFG.get("render", {}), **VIBES["reflective"].get("pace", {}),
               "narrate": True, "voice_speed": speed}

    requests.post(f"{api}/sendMessage", timeout=30, data={"chat_id": chat, "text":
                  f"🎙 Voice samples: {len(voices)} reels, same quote, speed {speed}. "
                  "Reply with the voice name you like (or 'none')."})
    tmp = tempfile.mkdtemp()
    for i, v in enumerate(voices):
        out = os.path.join(tmp, f"{v}.mp4")
        image = _abs(illustrations[i % len(illustrations)])
        try:
            info = render_quote_reel(QUOTE, [image], out, music=_abs(music) if music else None,
                                     options={**options, "voice": v}, seed=7)
        except Exception as e:
            print(f"[Voices] {v} failed: {e}")
            continue
        ok, err = False, ""
        for attempt in range(3):          # Telegram sometimes drops large uploads; try again
            try:
                with open(out, "rb") as f:
                    r = requests.post(f"{api}/sendVideo", timeout=180, files={"video": (f"{v}.mp4", f)}, data={
                        "chat_id": chat, "caption": f"🎙 {v}", "supports_streaming": "true",
                        "width": 1080, "height": 1920})
                ok, err = bool(r.ok and r.json().get("ok")), r.text[:200]
                if ok:
                    break
            except requests.RequestException as e:
                err = str(e)[:200]
            time.sleep(5 * (attempt + 1))
        print(f"[Voices] {v}: {info.get('seconds', 0):.1f}s, {'sent' if ok else 'NOT sent: ' + err}")

if __name__ == "__main__":
    main()
