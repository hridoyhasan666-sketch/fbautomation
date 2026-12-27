"""
Quote Reel renderer: 1080x1920 vertical video for Facebook Reels.

Look: one to three calm illustrations (no faces), each with a very slow push-in and a soft dissolve
between them, film grain, dust specks, drifting glow particles, a handwritten caption line by line,
the script watermark, and soft copyright-free piano music. With a voice, each caption is on screen while its
line is spoken; without one, it stays long enough to read slowly.

Two ways in:
    render_quote_reel(quote, images, out_path)        # used by the daily pipeline (generate/reels.py)
    python -m render.quote_reel reels/sample.yaml     # hand-written scenes, for manual tests

Optional voice ("narrate": true): a Gemini voice (id "voice_...", see render/voice.py; if it fails the reel is
made without a voice) or, for tests and YAML reels with a voice section, Kokoro (Apache-2.0, offline,
kokoro-onnx). Model files are not in the repo: set KOKORO_DIR to a folder holding kokoro-v1.0.onnx and
voices-v1.0.bin (default models/kokoro). The voice is kept dry, and the music ducks under it.

Output follows Meta's Reels spec: H.264 High, yuv420p, progressive, constant 30 fps, a keyframe every
2 seconds (closed GOP), AAC-LC stereo at 48 kHz, +faststart, 3 to 90 seconds.
"""

import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from typing import Dict, List, Optional

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from render.voice import VoiceError, is_gemini_voice, speak

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_DIR = os.path.join(BASE_DIR, "assets", "fonts")
CAPTION_FONT = os.path.join(FONT_DIR, "GochiHand-Regular.ttf")
WATERMARK_FONT = os.path.join(FONT_DIR, "DancingScript.ttf")

W, H, FPS = 1080, 1920, 30
VOICE_SR = 24000
AUDIO_SR = 48000
MIN_SECONDS, MAX_SECONDS = 3.0, 90.0   # hard limits; the usual minimum is the "min_seconds" option

# Calm and slow by default. No voice: captions are timed for slow reading over soft music.
DEFAULTS = {
    "narrate": False,          # True = read the lines aloud with "voice"
    "voice_style": "",         # Gemini voice: how to read this reel (its mood)
    "voice_lead_in": 0.6,      # Gemini voice: music alone before the first word
    "read_base": 1.4,          # silent mode: seconds a caption stays, plus...
    "read_per_word": 0.42,     # ...this much per word (slow reading pace)
    "loudness": -16,           # target LUFS of the final mix
    "voice": "am_michael",
    "voice_speed": 0.8,        # Kokoro speed (1.0 = normal)
    "line_pause": 0.9,         # extra time after a line that ends mid-sentence
    "sentence_pause": 1.4,     # extra time after a line that ends a sentence
    "lead_in": 0.8,            # quiet image before the first word
    "tail": 2.2,               # hold on the last line after the voice ends
    "min_line_seconds": 2.6,
    "min_seconds": 10.0,       # every reel lasts at least this long (page owner, 2026-12-16)
    "max_words_per_line": 7,
    "zoom": 1.06,              # push-in over the whole time an image is on screen
    "dissolve": 0.9,           # seconds of crossfade between images
    "music_volume": 0.25,      # music level under a voice (music alone is set by "loudness")
    "watermark": "Sincerely Yours",
}


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        exe = shutil.which("ffmpeg")
        if not exe:
            raise RuntimeError("ffmpeg not found (install it or `pip install imageio-ffmpeg`).")
        return exe


# ---------------------------------------------------------------- text → lines

def audio_seconds(path: str) -> float:
    """Length of an audio file in seconds (0 if unknown), read from ffmpeg's header info."""
    try:
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True)
        m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    except Exception:
        return 0.0


def measure_lufs(cmd: List[str], graph: str, norm: str) -> float:
    """Loudness (LUFS) of a mix before levelling. `norm` is the part of the graph that would level it."""
    probe = graph.replace(norm, norm.split("loudnorm=")[0] + "ebur128")
    r = subprocess.run([cmd[0], "-hide_banner", *cmd[1:], "-filter_complex", probe, "-map", "[a]", "-f", "null", "-"],
                       capture_output=True, text=True, errors="replace")
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    if r.returncode != 0 or not found:
        raise RuntimeError(f"could not measure loudness: {r.stderr[-300:]}")
    return float(found[-1])


def split_quote(text: str, max_words: int = 7, min_words: int = 3) -> List[str]:
    """Breaks a quote into short spoken/caption lines, at punctuation first, then evenly by words."""
    text = re.sub(r"\s+", " ", text.strip())
    clauses = [c for c in re.split(r"(?<=[,;:.!?—])\s+", text) if c]
    lines: List[str] = []
    for c in clauses:
        words = c.split()
        if len(words) <= max_words:
            lines.append(c)
        else:
            lines += _natural_breaks(words, max_words)
    merged: List[str] = []
    for ln in lines:
        if merged:
            a, b = len(merged[-1].split()), len(ln.split())
            if (a < min_words or b < min_words) and a + b <= max_words + 2:
                merged[-1] = f"{merged[-1]} {ln}"
                continue
        merged.append(ln)
    return merged


_WEAK_END = {"a", "an", "the", "of", "to", "for", "in", "on", "at", "by", "with", "from", "and", "or", "but",
             "my", "your", "his", "her", "our", "their", "its", "is", "are", "was", "were", "be", "that", "as",
             "i", "we", "you", "he", "she", "they", "it", "not", "no", "so", "if", "than"}
_GOOD_START = {"and", "but", "or", "because", "that", "which", "who", "when", "while", "for", "if", "than",
               "to", "of", "with", "without", "as", "so", "until", "before", "after", "where"}
_BAD_START = {"is", "are", "was", "were", "be", "been", "being", "not", "it", "them", "me", "him", "us",
              "one", "own"}


def _natural_breaks(words: List[str], max_words: int) -> List[str]:
    """Splits one long clause into even lines that end on strong words and start on joining words."""
    n = len(words)
    k = math.ceil(n / max_words)
    target = n / k

    def cost(i: int, j: int) -> float:          # line = words[i:j]
        size = j - i
        if size < 2 or size > max_words + 1:
            return float("inf")
        c = 0.5 * (size - target) ** 2
        if j < n:
            if words[j - 1].lower().strip(",;:") in _WEAK_END:
                c += 8
            nxt = words[j].lower()
            if nxt in _GOOD_START:
                c -= 3
            elif nxt in _BAD_START:
                c += 6
        return c

    best = {0: (0.0, [])}
    for _ in range(k):
        nxt = {}
        for i, (c0, cuts) in best.items():
            for j in range(i + 2, min(n, i + max_words + 1) + 1):
                c = c0 + cost(i, j)
                if c < nxt.get(j, (float("inf"),))[0]:
                    nxt[j] = (c, cuts + [j])
        best = nxt
    if n not in best or best[n][0] == float("inf"):
        size = math.ceil(n / k)
        return [" ".join(words[i:i + size]) for i in range(0, n, size)]
    out, prev = [], 0
    for j in best[n][1]:
        out.append(" ".join(words[prev:j]))
        prev = j
    return out


def images_for_length(words: int, max_images: int = 3) -> int:
    """Few images keep it calm: short quotes stay on one picture."""
    n = 1 if words <= 15 else 2 if words <= 35 else 3
    return max(1, min(n, max_images))


# ---------------------------------------------------------------- voice

_KOKORO = None


def _kokoro():
    global _KOKORO
    if _KOKORO is None:
        from kokoro_onnx import Kokoro
        kdir = os.environ.get("KOKORO_DIR", os.path.join(BASE_DIR, "models", "kokoro"))
        _KOKORO = Kokoro(os.path.join(kdir, "kokoro-v1.0.onnx"), os.path.join(kdir, "voices-v1.0.bin"))
    return _KOKORO


def synth_lines(lines: List[str], voice: str, speed: float) -> List[np.ndarray]:
    lang = "en-gb" if voice.startswith("b") else "en-us"
    out = []
    for line in lines:
        if not line.strip():
            out.append(np.zeros(0, dtype=np.float32))
            continue
        audio, sr = _kokoro().create(line, voice=voice, speed=speed, lang=lang)
        assert sr == VOICE_SR
        out.append(trim_silence(np.asarray(audio, dtype=np.float32)))
    return out


def trim_silence(a: np.ndarray, thresh: float = 0.01) -> np.ndarray:
    idx = np.where(np.abs(a) > thresh)[0]
    if len(idx) == 0:
        return a
    pad = int(0.05 * VOICE_SR)
    return a[max(0, idx[0] - pad): idx[-1] + pad]


# ---------------------------------------------------------------- visual helpers

def load_cover(path: str, overscan: float = 1.10, grade: Optional[Dict] = None) -> Image.Image:
    """Image resized to cover the frame with room for a slow push-in, lightly graded."""
    im = Image.open(path).convert("RGB")
    g = grade or {}
    im = ImageEnhance.Brightness(im).enhance(g.get("brightness", 1.18))
    im = ImageEnhance.Color(im).enhance(g.get("saturation", 1.18))
    im = ImageEnhance.Contrast(im).enhance(g.get("contrast", 1.06))
    tw, th = int(W * overscan), int(H * overscan)
    scale = max(tw / im.width, th / im.height)
    im = im.resize((int(im.width * scale + 0.5), int(im.height * scale + 0.5)), Image.LANCZOS)
    left, top = (im.width - tw) // 2, (im.height - th) // 2
    return im.crop((left, top, left + tw, top + th))


def frame_at(src: Image.Image, progress: float, zoom_to: float) -> np.ndarray:
    """Crop that slowly zooms from the full overscan image toward its centre (eased)."""
    p = 0.5 - 0.5 * math.cos(math.pi * progress)
    z = 1.0 + (zoom_to - 1.0) * p
    cw, ch = src.width / z, src.height / z
    cx, cy = src.width / 2, src.height / 2
    box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
    return np.asarray(src.resize((W, H), Image.BILINEAR, box=box), dtype=np.float32)


def make_vignette() -> np.ndarray:
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    d = np.sqrt(((x - W / 2) / (W / 2)) ** 2 + ((y - H / 2) / (H / 2)) ** 2)
    return np.clip(1.0 - 0.22 * np.clip(d - 0.6, 0, None) ** 1.5, 0.55, 1.0)[..., None]


def make_grain(rng: np.random.Generator, n: int = 8, strength: float = 14.0) -> List[np.ndarray]:
    """Coarse film grain: noise at half resolution, scaled up."""
    out = []
    for _ in range(n):
        g = rng.normal(0, strength, (H // 2, W // 2)).astype(np.float32)
        g = np.repeat(np.repeat(g, 2, axis=0), 2, axis=1)
        out.append(g[..., None])
    return out


def glow_sprite(radius: int, color=(214, 230, 140)) -> np.ndarray:
    y, x = np.mgrid[-radius:radius + 1, -radius:radius + 1].astype(np.float32)
    d = np.sqrt(x * x + y * y) / radius
    a = np.clip(1 - d, 0, 1) ** 2.2
    return a[..., None] * np.array(color, dtype=np.float32)[None, None, :]


class Particles:
    """Small glowing dots drifting slowly upward with a gentle sway."""

    def __init__(self, rng: np.random.Generator, n: int = 12):
        self.rng = rng
        self.x = rng.uniform(0, W, n)
        self.y = rng.uniform(0, H, n)
        self.vy = rng.uniform(-22, -8, n)          # px per second
        self.phase = rng.uniform(0, 2 * np.pi, n)
        self.size = rng.integers(7, 15, n)
        self.sprites = {int(s): glow_sprite(int(s)) for s in set(self.size.tolist())}

    def draw(self, frame: np.ndarray, t: float, dt: float):
        self.y += self.vy * dt
        wrap = self.y < -20
        self.y[wrap] = H + 20
        self.x[wrap] = self.rng.uniform(0, W, wrap.sum())
        for i in range(len(self.x)):
            r = int(self.size[i])
            px = int(self.x[i] + 18 * np.sin(t * 0.5 + self.phase[i]))
            py = int(self.y[i])
            flicker = 0.45 + 0.35 * np.sin(t * 1.4 + self.phase[i] * 3)
            x0, y0, x1, y1 = px - r, py - r, px + r + 1, py + r + 1
            if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
                continue
            frame[y0:y1, x0:x1] += self.sprites[r] * flicker


class Dust:
    """Occasional dark specks and hairs, like an old print, changing every few frames.
    Each speck is drawn on a small patch, so it costs almost nothing per frame."""

    PATCH = 72

    def __init__(self, rng: np.random.Generator):
        self.rng = rng
        self.patches: List = []
        self.frames_left = 0

    def _speck(self) -> np.ndarray:
        P = self.PATCH
        im = Image.new("L", (P, P), 0)
        d = ImageDraw.Draw(im)
        c = P / 2
        if self.rng.random() < 0.7:
            r = self.rng.uniform(2, 6)
            d.ellipse([c - r, c - r * 0.7, c + r, c + r * 0.7], fill=150)
        else:
            pts = [(c + self.rng.uniform(-30, 30), c + self.rng.uniform(-30, 30)) for _ in range(3)]
            d.line([(c, c)] + pts, fill=110, width=2)
        return 1 - 0.75 * np.asarray(im.filter(ImageFilter.GaussianBlur(1.2)), dtype=np.float32)[..., None] / 255

    def draw(self, frame: np.ndarray):
        if self.frames_left <= 0:
            self.frames_left = int(self.rng.integers(3, 9))
            self.patches = []
            if self.rng.random() < 0.55:
                P = self.PATCH
                for _ in range(int(self.rng.integers(1, 4))):
                    x, y = int(self.rng.uniform(0, W - P)), int(self.rng.uniform(0, H - P))
                    self.patches.append((y, x, self._speck()))
        self.frames_left -= 1
        for y, x, patch in self.patches:
            frame[y:y + self.PATCH, x:x + self.PATCH] *= patch


class Overlay:
    """An RGBA layer blended only inside its visible box (captions and watermark are small)."""

    def __init__(self, im: Image.Image):
        box = im.getchannel("A").getbbox()
        self.box = box
        if box:
            x0, y0, x1, y1 = box
            a = np.asarray(im.crop(box), dtype=np.float32)
            self.rgb, self.alpha = a[..., :3], a[..., 3:] / 255

    def blend(self, frame: np.ndarray, strength: float = 1.0):
        if not self.box or strength <= 0:
            return
        x0, y0, x1, y1 = self.box
        region = frame[y0:y1, x0:x1]
        region += (self.rgb - region) * (self.alpha * strength)


def balanced_lines(text: str, font, max_width: int, d: ImageDraw.ImageDraw) -> List[str]:
    """Fewest lines that fit, with the words spread evenly (no lonely last word)."""
    words = text.split()
    for n in range(1, len(words) + 1):
        best = None

        def split(ws, k):
            if k == 1:
                yield [" ".join(ws)]
                return
            for i in range(1, len(ws) - k + 2):
                for rest in split(ws[i:], k - 1):
                    yield [" ".join(ws[:i])] + rest

        for cand in split(words, n):
            widest = max(d.textlength(c, font=font) for c in cand)
            if widest <= max_width and (best is None or widest < best[0]):
                best = (widest, cand)
        if best:
            return best[1]
    return words


def caption_scrim(src: Image.Image) -> float:
    """How dark the haze behind a caption should be (0-1): stronger when the middle of the picture is bright."""
    band = src.crop((0, int(src.height * 0.36), src.width, int(src.height * 0.64))).convert("L")
    band = band.resize((64, 32))
    a = np.asarray(band, dtype=np.float32)
    lum = 0.5 * a.mean() + 0.5 * np.percentile(a, 85)   # bright patches matter, not just the average
    return float(np.clip(0.15 + (lum - 70) / 130 * 0.35, 0.15, 0.48))


def text_layer(text: str, font_size: int = 58, max_width: int = 860, center_y: float = 0.5,
               sub: str = "", scrim: float = 0.4, script: bool = False) -> Image.Image:
    """RGBA layer: caption with a soft dark haze behind it, a dark halo and outline, and an optional
    small attribution line. The haze (scrim, 0-1) keeps white text readable on bright pictures.
    script: the signature font, not in capitals (the "Sincerely yours" that ends a letter)."""
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = ImageFont.truetype(WATERMARK_FONT if script else CAPTION_FONT, font_size)
    lines = balanced_lines(text if script else text.upper(), font, max_width, d) if text else []
    lh = int(font_size * 1.18)
    y0 = int(H * center_y - len(lines) * lh / 2)
    sub_size = min(int(font_size * 0.62), 44)
    sf = ImageFont.truetype(CAPTION_FONT, sub_size)
    sub_y = y0 + len(lines) * lh + 26
    if not lines and not sub:
        return layer

    # Haze: a wide, very soft dark band behind the whole text block.
    top = y0 - 40
    bottom = (sub_y + sub_size + 30) if sub else (y0 + len(lines) * lh + 30)
    widest = max([d.textlength(ln, font=font) for ln in lines] +
                 ([d.textlength(sub.upper(), font=sf)] if sub else []))
    haze = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(haze).ellipse((W / 2 - widest / 2 - 120, top - 30, W / 2 + widest / 2 + 120, bottom + 30),
                                 fill=(8, 8, 12, int(255 * scrim)))
    haze = haze.filter(ImageFilter.GaussianBlur(95))

    # Halo: thick dark stroke, blurred, so each letter stands off the picture.
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    for i, ln in enumerate(lines):
        x = (W - d.textlength(ln, font=font)) / 2
        hd.text((x + 1, y0 + i * lh + 3), ln, font=font, fill=(0, 0, 0, 235), stroke_width=7, stroke_fill=(0, 0, 0, 235))
        d.text((x, y0 + i * lh), ln, font=font, fill=(252, 250, 245, 255), stroke_width=2, stroke_fill=(20, 18, 16, 200))
    if sub:
        x = (W - d.textlength(sub.upper(), font=sf)) / 2
        hd.text((x + 1, sub_y + 2), sub.upper(), font=sf, fill=(0, 0, 0, 230), stroke_width=5, stroke_fill=(0, 0, 0, 230))
        d.text((x, sub_y), sub.upper(), font=sf, fill=(235, 214, 165, 245), stroke_width=1, stroke_fill=(20, 18, 16, 190))
    halo = halo.filter(ImageFilter.GaussianBlur(7))
    return Image.alpha_composite(Image.alpha_composite(haze, halo), layer)


def watermark_layer(text: str) -> Image.Image:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if not text:
        return layer
    d = ImageDraw.Draw(layer)
    wf = ImageFont.truetype(WATERMARK_FONT, 40)
    x = (W - d.textlength(text, font=wf)) / 2
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((x + 2, int(H * 0.815) + 2), text, font=wf, fill=(0, 0, 0, 160))
    d.text((x, int(H * 0.815)), text, font=wf, fill=(245, 242, 235, 215))
    return Image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(4)), layer)


# ---------------------------------------------------------------- core render

def _render(images: List[str], segments: List[Dict], out_path: str, opts: Dict,
            music: Optional[str] = None, seed: int = 7, grade: Optional[Dict] = None) -> Dict:
    """
    images:   image paths.
    segments: [{"img": index into images, "text": caption, "say": spoken line ("" = silent), "sub": ""}]
    Each segment's caption is on screen exactly while its line is spoken (plus a calm pause).
    Optional per segment: "size" (font size), "script" (signature font), "instant" (no fade-in, so the
    very first frame already shows the words), "hide_watermark".
    """
    o = {**DEFAULTS, **{k: v for k, v in opts.items() if v is not None}}
    ff = ffmpeg_exe()
    rng = np.random.default_rng(seed)

    narrate = bool(o["narrate"])
    natural: List[float] = []      # Gemini voice: the pause it left after each line
    if narrate and is_gemini_voice(o["voice"]):
        try:
            voices, natural = speak([s.get("say", "") for s in segments], o["voice"], o["voice_style"])
        except VoiceError as e:
            print(f"[Reel] No voice, captions and music only: {e}")
            narrate = False
            voices = [np.zeros(0, dtype=np.float32) for _ in segments]
    elif narrate:
        voices = synth_lines([s.get("say", "") for s in segments], o["voice"], float(o["voice_speed"]))
    else:
        voices = [np.zeros(0, dtype=np.float32) for _ in segments]

    # Timing follows the voice (or slow reading when silent), then a pause, longer after a sentence.
    durations, voice_at = [], []
    for i, (seg, a) in enumerate(zip(segments, voices)):
        lead = float(o["lead_in"]) if i == 0 else 0.25
        if natural and i == 0:
            lead = float(o["voice_lead_in"])
        if narrate:
            spoken = len(a) / VOICE_SR
        else:
            words = len((seg.get("text", "") + " " + seg.get("sub", "")).split())
            spoken = float(o["read_base"]) + float(o["read_per_word"]) * words
        if i == len(segments) - 1:
            after = float(o["tail"])
        elif seg.get("pause") is not None:
            after = float(seg["pause"])
        elif natural:
            after = min(max(natural[i] - 0.25, 0.35), 1.6)      # the next line starts 0.25 s into its caption
        else:
            ends_sentence = re.search(r"[.!?…]['\"”’]?$", (seg.get("say") or seg.get("text", "")).strip()) is not None
            after = float(o["sentence_pause"] if ends_sentence else o["line_pause"])
        durations.append(max(lead + spoken + after, float(o["min_line_seconds"])))
        voice_at.append(lead)
    total = sum(durations)
    if total > MAX_SECONDS:
        raise ValueError(f"Reel would be {total:.1f}s; Facebook Reels allow at most {MAX_SECONDS:.0f}s.")
    floor = max(MIN_SECONDS, float(o.get("min_seconds") or 0))
    if total < floor:
        # Short quote: stretch every line evenly so it reads slower, instead of freezing on the last one.
        scale = floor / total
        durations = [d_ * scale for d_ in durations]
        total = sum(durations)

    frame_counts = [int(round(d * FPS)) for d in durations]
    n_frames = sum(frame_counts)
    T = n_frames / FPS

    tmp = tempfile.mkdtemp(prefix="reel_")
    try:
        voice_wav = None
        if narrate:
            voice_track = np.zeros(int((T + 0.5) * VOICE_SR), dtype=np.float32)
            t = 0.0
            for i, a in enumerate(voices):
                start = int((t + voice_at[i]) * VOICE_SR)
                voice_track[start:start + len(a)] += a
                t += frame_counts[i] / FPS
            voice_track *= 0.85 / (np.abs(voice_track).max() or 1.0)
            import soundfile as sf
            voice_wav = os.path.join(tmp, "voice.wav")
            sf.write(voice_wav, voice_track, VOICE_SR)

        # Frames for each image: from its first segment to its last.
        img_frames: Dict[int, int] = {}
        for seg, n in zip(segments, frame_counts):
            img_frames[seg["img"]] = img_frames.get(seg["img"], 0) + n

        vignette = make_vignette()
        grains = make_grain(rng)
        particles, dust = Particles(rng), Dust(rng)
        watermark = Overlay(watermark_layer(o["watermark"]))
        silent = os.path.join(tmp, "video.mp4")
        proc = subprocess.Popen(
            [ff, "-y", "-loglevel", "error",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
             "-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-level", "4.1",
             "-crf", "22", "-maxrate", "5M", "-bufsize", "10M",
             "-r", str(FPS), "-g", str(FPS * 2), "-keyint_min", str(FPS * 2), "-sc_threshold", "0",
             "-flags", "+cgop", "-pix_fmt", "yuv420p", silent],
            stdin=subprocess.PIPE)

        frame_no, cur_img, img_pos, src = 0, None, 0, None
        prev_last: Optional[np.ndarray] = None
        dissolve_n = int(float(o["dissolve"]) * FPS)
        fade_in, fade_out = int(0.6 * FPS), int(0.45 * FPS)
        for si, (seg, n) in enumerate(zip(segments, frame_counts)):
            if seg["img"] != cur_img:
                cur_img, img_pos = seg["img"], 0
                src = load_cover(images[cur_img], grade=grade)
            caption = Overlay(text_layer(seg.get("text", ""), font_size=int(seg.get("size") or 58),
                                         sub=seg.get("sub", ""), scrim=caption_scrim(src),
                                         script=bool(seg.get("script"))))
            last_seg = si == len(segments) - 1
            img_total = img_frames[cur_img]
            for f in range(n):
                tt = frame_no / FPS
                img = frame_at(src, img_pos / max(img_total - 1, 1), float(seg.get("zoom") or o["zoom"]))
                img *= vignette
                if prev_last is not None and img_pos < dissolve_n:
                    k = img_pos / dissolve_n
                    img *= k
                    img += prev_last * (1 - k)
                if img_pos == img_total - 1:
                    prev_last = img.copy()
                dust.draw(img)
                particles.draw(img, tt, 1 / FPS)
                img += grains[int(rng.integers(len(grains)))]
                # Caption eases in as the line starts and out before the next one.
                a = 1.0 if seg.get("instant") else min(1.0, f / fade_in)
                if not last_seg:
                    a = min(a, (n - 1 - f) / fade_out)
                caption.blend(img, a)
                if not seg.get("hide_watermark"):
                    watermark.blend(img)
                np.clip(img, 0, 255, out=img)
                proc.stdin.write(img.astype(np.uint8).tobytes())
                frame_no += 1
                img_pos += 1
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg failed while encoding frames")

        # Audio, AAC-LC 48 kHz, loudness-normalised:
        #  - music only: soft fade in/out;
        #  - voice: dry and close (no room echo), music ducks under it while it speaks;
        #  - neither: a silent track (Reels need an audio stream).
        fade = (f"afade=t=in:d=1.5,afade=t=out:st={max(T - 2.5, 0):.3f}:d=2.5")
        norm = (f"apad,atrim=0:{T:.3f},loudnorm=I={float(o['loudness'])}:TP=-1.5:LRA=11,"
                f"aresample={AUDIO_SR}")
        # Long tracks: start at a random point (seeded per reel) so reels sharing one song don't all sound alike.
        m_start = 0.0
        if music:
            m_len = audio_seconds(music)
            if m_len > T + 20:
                m_start = float(rng.uniform(5.0, m_len - T - 5.0))
        music_in = (f"aresample={AUDIO_SR},aformat=channel_layouts=stereo,"
                    f"atrim={m_start:.3f}:{m_start + T:.3f},asetpts=PTS-STARTPTS")
        voice_chain = (f"aresample={AUDIO_SR},aformat=channel_layouts=stereo,highpass=f=80,"
                       f"equalizer=f=180:t=q:w=1:g=2,acompressor=threshold=-18dB:ratio=3:attack=5:release=150")
        args, n_in = [], 0

        def add(*a):
            nonlocal n_in
            args.extend(a)
            n_in += 1
            return n_in - 1

        if voice_wav and music:
            v, m = add("-i", voice_wav), add("-stream_loop", "-1", "-i", music)
            fc = (f"[{v}:a]{voice_chain},asplit=2[v][key];"
                  f"[{m}:a]{music_in},volume={float(o['music_volume'])},{fade}[mu];"
                  f"[mu][key]sidechaincompress=threshold=0.02:ratio=6:attack=30:release=500[duck];"
                  f"[v][duck]amix=inputs=2:normalize=0:duration=longest,{norm}[a]")
            # One fixed gain for the whole reel: loudnorm rides the level and would lift the ducked music back up.
            gain = float(o["loudness"]) - measure_lufs([ff, *args], fc, norm)
            fc = fc.replace(norm, f"apad,atrim=0:{T:.3f},volume={gain:.2f}dB,alimiter=limit=0.84:level=false,"
                                  f"aresample={AUDIO_SR}")
        elif voice_wav:
            v = add("-i", voice_wav)
            fc = f"[{v}:a]{voice_chain},{norm}[a]"
        elif music:
            m = add("-stream_loop", "-1", "-i", music)
            fc = f"[{m}:a]{music_in},{fade},{norm}[a]"
        else:
            m = add("-f", "lavfi", "-i", f"anullsrc=r={AUDIO_SR}:cl=stereo")
            fc = f"[{m}:a]atrim=0:{T:.3f}[a]"
        vid = add("-i", silent)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        subprocess.run(
            [ff, "-y", "-loglevel", "error", *args, "-filter_complex", fc,
             "-map", f"{vid}:v", "-map", "[a]", "-c:v", "copy",
             "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ar", str(AUDIO_SR), "-ac", "2",
             "-t", f"{T:.3f}", "-movflags", "+faststart", out_path],
            check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    size_mb = os.path.getsize(out_path) / 1e6
    print(f"[Reel] {out_path}  ({T:.1f}s, {len(set(s['img'] for s in segments))} images, "
          f"{len(segments)} lines, {size_mb:.1f} MB)")
    return {"path": out_path, "seconds": round(T, 2), "width": W, "height": H, "size_mb": round(size_mb, 1),
            "images": len(set(s["img"] for s in segments)), "voice": narrate}


# ---------------------------------------------------------------- public API

def plan_segments(quote: Dict, n_images: int, reveal: bool = True, max_words: int = 7) -> List[Dict]:
    """Quote → caption/voice lines, spread over n_images in order. Ends with the attribution if reveal."""
    lines = split_quote(quote["text"], max_words=max_words)
    n_images = max(1, min(n_images, len(lines)))
    per = len(lines) / n_images
    segs = [{"img": min(int(i / per), n_images - 1), "text": ln, "say": ln} for i, ln in enumerate(lines)]
    if reveal and not quote.get("author"):
        segs[-1]["pause"] = 2.4  # no author to credit: just let the last line breathe
    elif reveal:
        segs[-1]["pause"] = 1.6
        segs.append({"img": n_images - 1, "text": f"— {quote['author']}", "sub": quote.get("book", ""),
                     "say": ""})      # the name is shown, not read
    else:
        segs.append({"img": n_images - 1, "text": "— ?", "say": ""})
    return segs


def render_quote_reel(quote: Dict, images: List[str], out_path: str, music: Optional[str] = None,
                      reveal: bool = True, options: Optional[Dict] = None, seed: Optional[int] = None) -> Dict:
    """
    Renders one quote reel. `quote` needs text and author (book optional). `images` are the backgrounds
    to use in order; pass as many as images_for_length() asks for. Returns path, seconds and size.
    """
    opts = dict(options or {})
    segs = plan_segments(quote, len(images), reveal=reveal,
                         max_words=int(opts.get("max_words_per_line") or DEFAULTS["max_words_per_line"]))
    segs[0]["instant"] = True      # the first frame already shows the words (it may become the cover)
    used = sorted(set(s["img"] for s in segs))
    return _render([images[i] for i in used], segs, out_path, opts, music=music,
                   seed=seed if seed is not None else zlib.crc32(quote["text"].encode()) % 10_000)


def render_text_reel(lines: List[str], images: List[str], out_path: str, music: Optional[str] = None,
                     options: Optional[Dict] = None, seed: Optional[int] = None) -> Dict:
    """
    Renders a reel from new text already split into caption lines (no attribution card).
    Lines are spread over the images in order; the last line holds a little longer (the tail).
    """
    lines = [ln.strip() for ln in lines if ln.strip()]
    n = max(1, min(len(images), len(lines)))
    per = len(lines) / n
    segs = [{"img": min(int(i / per), n - 1), "text": ln, "say": ln} for i, ln in enumerate(lines)]
    segs[0]["instant"] = True      # the first frame already shows the words (it may become the cover)
    return _render(images[:n], segs, out_path, dict(options or {}), music=music,
                   seed=seed if seed is not None else zlib.crc32(" ".join(lines).encode()) % 10_000)


def render_letter_reel(letter: Dict, number: int, images: List[str], out_path: str, music: Optional[str] = None,
                       options: Optional[Dict] = None, seed: Optional[int] = None) -> Dict:
    """
    Renders one "Sincerely Yours" letter (data/letters.yaml): a big "To the one who..." that is there from the
    first frame, the letter line by line, then the signature.
    """
    body = [ln.strip() for ln in letter["lines"] if ln.strip()]
    n = max(1, min(len(images), len(body) + 1))
    per = (len(body) + 1) / n
    segs = [{"img": 0, "text": letter["to"], "sub": f"Letter No. {number}", "size": 96, "instant": True, "pause": 0.6,
             "say": letter["to"]}]
    segs += [{"img": min(int((i + 1) / per), n - 1), "text": ln, "say": ln, "size": 66} for i, ln in enumerate(body)]
    segs.append({"img": n - 1, "text": "Sincerely yours", "say": "Sincerely yours.",
                 "sub": "another letter soon", "size": 124, "script": True,
                 "hide_watermark": True})
    opts = {**(options or {}), "lead_in": 0.0}
    return _render(images[:n], segs, out_path, opts, music=music,
                   seed=seed if seed is not None else zlib.crc32(letter["to"].encode()) % 10_000)


def build_reel(spec: Dict, out_path: str) -> Dict:
    """Hand-written YAML spec: one image per scene, own caption and spoken line (see reels/*.yaml)."""
    v = spec.get("voice", {})
    images, segs = [], []
    for sc in spec["scenes"]:
        images.append(os.path.join(BASE_DIR, sc["image"]))
        segs.append({"img": len(images) - 1, "text": sc["text"], "say": sc.get("say", sc["text"]),
                     "sub": sc.get("sub", ""), "zoom": sc.get("zoom"), "pause": sc.get("pause")})
    music = spec.get("music") or {}
    opts = {"narrate": bool(v), "voice": v.get("name"), "voice_speed": v.get("speed"), "line_pause": v.get("pause"),
            "tail": spec.get("tail_seconds"), "watermark": spec.get("watermark", ""),
            "music_volume": music.get("volume")}
    return _render(images, segs, out_path, opts,
                   music=os.path.join(BASE_DIR, music["file"]) if music.get("file") else None,
                   seed=spec.get("seed", 7), grade=spec.get("grade"))


if __name__ == "__main__":
    spec_path = sys.argv[1]
    with open(spec_path, encoding="utf-8") as f:
        spec = yaml.safe_load(f)
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        BASE_DIR, "data", "rendered_reels", os.path.splitext(os.path.basename(spec_path))[0] + ".mp4")
    build_reel(spec, out)
