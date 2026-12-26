"""
Narrator voice for reels: Gemini text-to-speech with the page's own designed voice (config reels.render.voice,
an id starting with "voice_", stored in the Google account behind GEMINI_API_KEY).

The free tier allows only 10 requests a day per model, so a whole reel is read in ONE request, with a pause
between caption lines, and the recording is then cut at those pauses. If the main model fails or its daily limit
is used up, the Lite model is tried; if that fails too, VoiceError is raised and the reel is made without a voice.
"""

import base64
import io
import itertools
import os
from typing import Any, List, Tuple

import numpy as np
import requests

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODELS = ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")
BASE_STYLE = "intimate, like reading a poem quietly to one person, natural pace"
SR = 24000
HOP = SR // 100          # 10 ms


class VoiceError(RuntimeError):
    pass


def is_gemini_voice(voice: str) -> bool:
    return str(voice or "").startswith("voice_")


def script(lines: List[str]) -> str:
    """The lines as one text, with a longer pause after a line that ends a sentence."""
    clean = [ln.replace("<", "").replace(">", "").strip() for ln in lines]
    out = clean[0]
    for prev, ln in zip(clean, clean[1:]):
        ends = prev.rstrip("'\"”’")[-1:] in ".!?…"
        out += f" {'<long pause>' if ends else '<short pause>'} {ln}"
    return out


def _find_audio(o: Any) -> str:
    """The base64 audio inside the API's reply, wherever it sits."""
    if isinstance(o, dict):
        if isinstance(o.get("data"), str) and len(o["data"]) > 5000:
            return o["data"]
        o = list(o.values())
    if isinstance(o, list):
        for x in o:
            found = _find_audio(x)
            if found:
                return found
    return ""


def _request(text: str, voice: str, style: str, model: str) -> np.ndarray:
    import soundfile as sf
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise VoiceError("GEMINI_API_KEY is missing")
    try:
        r = requests.post(URL, headers={"x-goog-api-key": key}, timeout=60, json={
            "model": model,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text, "annotations": [
                {"type": "speech_metadata", "style": style}]}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]}})
        if not r.ok:
            raise VoiceError(f"{r.status_code} {r.text[:200]}")
        audio, sr = sf.read(io.BytesIO(base64.b64decode(_find_audio(r.json()))), dtype="float32")
    except VoiceError:
        raise
    except Exception as e:        # network trouble or an unreadable reply
        raise VoiceError(f"{type(e).__name__}: {str(e)[:150]}")
    if sr != SR or audio.ndim != 1:
        raise VoiceError(f"unexpected audio format ({sr} Hz, {audio.ndim} channels)")
    return audio


def split_at_pauses(audio: np.ndarray, lines: List[str]) -> Tuple[List[np.ndarray], List[float]]:
    """
    Cuts one recording into its lines. Lines can hold pauses of their own (commas, full stops), so the cuts are
    the set of pauses that are long AND sit where each line should end, judged by the length of its text.
    Returns the lines and the natural pause after each (0 after the last).
    """
    rms = np.array([np.sqrt(np.mean(audio[i:i + HOP] ** 2)) for i in range(0, len(audio) - HOP, HOP)])
    if not len(rms) or rms.max() < 1e-3:
        raise VoiceError("the recording is silent")
    loud = np.where(rms > np.percentile(rms, 95) * 0.06)[0]
    first, last = loud[0], loud[-1] + 1
    words = sum(len(ln.split()) for ln in lines)
    if not 0.12 <= (last - first) / 100 / max(words, 1) <= 1.5:
        raise VoiceError("the recording is much too short or too long for its text")
    gaps = [(a + 1, b) for a, b in zip(loud, loud[1:]) if b - a - 1 >= 12]        # pauses of 0.12 s or more
    need = len(lines) - 1
    if len(gaps) < need:
        raise VoiceError(f"only {len(gaps)} pauses for {len(lines)} lines")
    # Where each pause sits, as a share of the time actually spoken.
    silent_before = np.cumsum([0] + [b - a for a, b in gaps])
    spoken = max(last - first - silent_before[-1], 1)
    at = [(a - first - silent_before[i]) / spoken for i, (a, _) in enumerate(gaps)]
    chars = np.cumsum([len(ln) for ln in lines])
    want = [c / chars[-1] for c in chars[:-1]]
    # Only the longest pauses are candidates: keeps the search small on long letters.
    keep = sorted(sorted(range(len(gaps)), key=lambda i: gaps[i][0] - gaps[i][1])[:need + 6])

    def score(pick):
        return sum(min(gaps[g][1] - gaps[g][0], 120) / 100 - 12 * abs(at[g] - w) for g, w in zip(pick, want))

    cuts = [gaps[g] for g in max(itertools.combinations(keep, need), key=score)]
    starts = [first] + [b for _, b in cuts]
    ends = [a for a, _ in cuts] + [last]
    pad = 4                                                                     # 40 ms so no sound is clipped
    parts = [audio[max(0, s - pad) * HOP:(e + pad) * HOP].copy() for s, e in zip(starts, ends)]
    return parts, [(b - a) / 100 for a, b in cuts] + [0.0]


def speak(lines: List[str], voice: str, style: str = "") -> Tuple[List[np.ndarray], List[float]]:
    """Reads the lines in one take. Empty lines stay silent. Returns audio per line and the pause after it."""
    spoken = [i for i, ln in enumerate(lines) if ln.strip()]
    if not spoken:
        raise VoiceError("nothing to say")
    said = [lines[i].strip() for i in spoken]
    full_style = f"{BASE_STYLE}; {style}" if style else BASE_STYLE
    errors = []
    for model in MODELS:
        try:
            parts, pauses = split_at_pauses(_request(script(said), voice, full_style, model), said)
        except VoiceError as e:
            print(f"[Voice] {model}: {e}")
            errors.append(f"{model}: {e}")
            continue
        print(f"[Voice] Read {len(said)} lines with {model}.")
        audio, after = [np.zeros(0, dtype=np.float32) for _ in lines], [0.0] * len(lines)
        for i, a, p in zip(spoken, parts, pauses):
            audio[i], after[i] = a, p
        return audio, after
    raise VoiceError("; ".join(errors))
