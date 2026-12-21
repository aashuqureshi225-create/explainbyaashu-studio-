#!/usr/bin/env python3
"""
ExplainByAashu Studio - cloud video orchestrator.

Runs inside GitHub Actions (ubuntu-latest). Pipeline:
  1. plan.json      script + storyboard (HF LLM if HF_TOKEN exists, else Hindi template)
  2. voiceover      edge-tts (hi-IN-MadhurNeural), exact length measured with ffprobe
  3. visuals        Pillow glass slides + optional Hugging Face B-roll, FFmpeg animation
  4. captions.srt   timed from the real audio duration of every scene
  5. final render   fades, optional BGM at -20 dB, loudnorm, H.264/AAC MP4
  6. seo.json       title, description, 10 hashtags (+ release_body.md for the web app)

Every optional stage has a fallback, so the job keeps going when a Space is busy,
a font is missing, or a network call fails.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, features

ROOT = Path(__file__).resolve().parent
FPS = 30
CHANNEL = "ExplainByAashu"
HANDLE = "@explainbyaashu"
SCENE_PAD = 0.45          # seconds of breathing room after each narration
FADE = 0.25               # scene fade in/out seconds


def log(msg: str) -> None:
    print(f"[studio] {msg}", flush=True)


def str2bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


# --------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------
def run(cmd, cwd=None, check=True):
    """Run a command, raise a readable error with the stderr tail on failure."""
    cmd = [str(c) for c in cmd]
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd)[:160]}\n{proc.stderr[-1800:]}"
        )
    return proc


def probe_duration(path: Path) -> float:
    proc = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", path])
    return float(proc.stdout.strip())


def run_with_timeout(fn, timeout: float):
    """Run fn() in a daemon thread; raise TimeoutError if it takes too long."""
    box = {}

    def target():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"timed out after {timeout}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def load_tools() -> dict:
    path = ROOT / "tools.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log(f"WARNING: could not read tools.json ({exc}); using built-in defaults")
        return {}


# --------------------------------------------------------------------------
# 1. Script & storyboard
# --------------------------------------------------------------------------
POINT_TEMPLATES = [
    ("{t} क्या है?", "बुनियादी बात",
     "सबसे पहले समझते हैं कि {t} असल में क्या है। इसे आसान भाषा में जानना बहुत जरूरी है, ताकि आगे की बातें साफ़ समझ आएं।",
     ["सरल भाषा में मतलब", "असली पहचान", "आगे की नींव"]),
    ("यह क्यों जरूरी है?", "इसका फ़ायदा और असर",
     "अब सवाल आता है कि यह हमारे लिए क्यों मायने रखता है। इसे जानने से रोज़मर्रा के फ़ैसले आसान और बेहतर हो जाते हैं।",
     ["रोज़ की ज़िंदगी में असर", "समय और पैसे की बचत", "बेहतर फ़ैसले"]),
    ("यह कैसे काम करता है?", "सरल तरीके से समझें",
     "आइए देखते हैं कि यह अंदर से कैसे काम करता है। इसे छोटे-छोटे हिस्सों में बाँटकर समझना सबसे आसान रहता है।",
     ["पहला हिस्सा", "दूसरा हिस्सा", "दोनों का मेल"]),
    ("आम गलतियां", "इन गलतियों से बचें",
     "लोग अक्सर कुछ आम गलतियां कर देते हैं। इन पर ध्यान दें, तो आप बहुत सारा समय और मेहनत बचा सकते हैं।",
     ["जल्दबाज़ी में फ़ैसला", "आधी जानकारी", "सही तरीका अपनाएं"]),
    ("आगे क्या करें?", "आज से शुरुआत करें",
     "अब आप बुनियादी बातें जान चुके हैं। अगला कदम है इसे असल ज़िंदगी में आज़माना और लगातार सीखते रहना।",
     ["छोटी शुरुआत करें", "रोज़ अभ्यास करें", "सीखते रहें"]),
]
POINT_PICKS = {3: [0, 2, 4], 4: [0, 1, 2, 4], 5: [0, 1, 2, 3, 4]}


def short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def template_plan(topic: str, points: int) -> dict:
    ascii_topic = topic if topic.isascii() else ""
    base_prompt = "cinematic abstract dark background with soft blue light, slow motion, no text"
    scenes = [{
        "kind": "intro",
        "title": "स्वागत है",
        "on_screen_text": short(topic, 70),
        "narration": f"नमस्ते दोस्तों, एक्सप्लेन बाय आशु में आपका स्वागत है। आज के वीडियो में हम {topic} के बारे में जानेंगे।",
        "broll_prompt": f"{ascii_topic} {base_prompt}".strip(),
        "bullets": [],
    }]
    for idx in POINT_PICKS[points]:
        title, onscreen, narr, bullets = POINT_TEMPLATES[idx]
        scenes.append({
            "kind": "point",
            "title": short(title.format(t=topic), 60),
            "on_screen_text": short(onscreen, 70),
            "narration": narr.format(t=topic),
            "broll_prompt": f"{ascii_topic} {base_prompt}".strip(),
            "bullets": bullets,
        })
    scenes.append({
        "kind": "outro",
        "title": "धन्यवाद",
        "on_screen_text": f"Subscribe to {HANDLE}",
        "narration": "अगर वीडियो पसंद आया हो, तो चैनल एक्सप्लेन बाय आशु को सब्सक्राइब ज़रूर करें। मिलते हैं अगले वीडियो में।",
        "broll_prompt": "glowing subscribe bell abstract dark background, soft blue light, no text",
        "bullets": [],
    })
    return {
        "title": f"{short(topic, 60)} आसान हिंदी में | {CHANNEL}",
        "summary": f"{short(topic, 80)} को आसान हिंदी में समझें।",
        "hashtags": [],
        "scenes": scenes,
    }


SCRIPT_SYSTEM = (
    "You are a top Hindi YouTube scriptwriter for explainer videos. Write natural spoken Hindi "
    "in Devanagari script with simple words and short sentences. Reply with ONLY valid JSON, "
    "no markdown fences."
)
STRICT_EXTRA = (
    "\nIMPORTANT: every title, on_screen_text, narration and bullet MUST be written in Devanagari "
    "script, even if the topic is typed in English letters. Write English words in Devanagari too "
    "(for example स्मार्टफ़ोन, ट्रांजिस्टर). Never use Roman or Hinglish letters in the narration."
)


def script_prompt(topic: str, points: int) -> str:
    return (
        f"Topic: {topic}\n"
        f"Write a script for the channel {CHANNEL} with exactly {points + 2} scenes: "
        f"1 intro, {points} main points, 1 outro.\n"
        "Rules:\n"
        "- Write ALL text in Devanagari Hindi (English technical words also in Devanagari).\n"
        f"- Intro: open with a surprising question or fact about the topic, then welcome viewers to {CHANNEL}. 2 sentences.\n"
        "- Each main point: 3 short sentences, about 35-45 words, with one concrete example or number. "
        "Do NOT repeat the topic name or the heading inside the narration.\n"
        f"- Outro: one-sentence recap, then ask viewers to like and subscribe to {HANDLE}. 2 sentences.\n"
        "- Every scene must have a DIFFERENT heading. No emojis. Do not read out hashtags or web addresses.\n"
        "- bullets: for each main point exactly 3 short key phrases (max 5 words each) that appear on "
        "screen one by one while the narration plays. Use [] for intro and outro.\n"
        "- image_prompt: a detailed English description of ONE clear visual (subject, setting, lighting), "
        "same art style in every scene, absolutely no text, letters, logos or real people's faces.\n"
        'JSON shape: {"title": "catchy Hindi/Hinglish YouTube title under 70 chars", '
        '"summary": "one Hindi sentence", "hashtags": ["#a", "...up to 10"], '
        '"scenes": [{"title": "short Hindi heading", "on_screen_text": "max 8 Hindi words", '
        '"narration": "spoken Hindi", "bullets": ["...", "...", "..."], '
        '"image_prompt": "English visual description"}]}'
    )


def deva_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha() or "\u0900" <= c <= "\u097f"]
    if not letters:
        return 0.0
    return sum(1 for c in letters if "\u0900" <= c <= "\u097f") / len(letters)


def parse_plan(content: str, points: int):
    """Turn an LLM reply into a validated plan dict, or None."""
    match = re.search(r"\{.*\}", content or "", re.S)
    if not match:
        return None
    plan = json.loads(match.group(0))
    scenes = plan.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != points + 2:
        return None
    clean = []
    for i, sc in enumerate(scenes):
        for key in ("title", "on_screen_text", "narration"):
            if not isinstance(sc.get(key), str) or not sc[key].strip():
                return None
        if deva_ratio(sc["narration"]) < 0.75:
            log("script rejected: narration is not in Devanagari (the Hindi voice cannot read it well)")
            return None
        img = sc.get("image_prompt") or sc.get("broll_prompt")
        if not isinstance(img, str) or not img.strip():
            img = "cinematic abstract dark background with soft blue light"
        kind = "intro" if i == 0 else ("outro" if i == len(scenes) - 1 else "point")
        raw_bullets = sc.get("bullets") if isinstance(sc.get("bullets"), list) else []
        bullets = [short(b, 44) for b in raw_bullets if isinstance(b, str) and b.strip()][:4]
        if kind != "point" or len(bullets) < 2:
            bullets = []
        clean.append({
            "kind": kind,
            "title": short(sc["title"], 60),
            "on_screen_text": short(sc["on_screen_text"], 70),
            "narration": " ".join(sc["narration"].split()),
            "bullets": bullets,
            "image_prompt": short(img, 300),
            "broll_prompt": short(img, 200),
        })
    clean[-1]["on_screen_text"] = f"Subscribe to {HANDLE}"
    tags = plan.get("hashtags") if isinstance(plan.get("hashtags"), list) else []
    return {
        "title": short(plan.get("title") or "", 90),
        "summary": short(plan.get("summary") or "", 160),
        "hashtags": [str(t) for t in tags if isinstance(t, str)],
        "scenes": clean,
    }


def gemini_plan(topic: str, points: int, cfg: dict, key: str):
    """Google Gemini (free API key from aistudio.google.com). Tries each model, strict retry if needed."""
    for attempt in range(2):
        prompt = script_prompt(topic, points) + (STRICT_EXTRA if attempt else "")
        body = {
            "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.8, "maxOutputTokens": 8192,
                                 "responseMimeType": "application/json"},
        }
        for model in cfg.get("models", ["gemini-3.5-flash-lite", "gemini-3.5-flash"]):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": key})
            try:
                with urllib.request.urlopen(req, timeout=cfg.get("timeout_seconds", 90)) as resp:
                    data = json.load(resp)
                text = "".join(part.get("text", "") for part in data["candidates"][0]["content"]["parts"])
                plan = parse_plan(text, points)
                if plan:
                    log(f"script written by Gemini model {model}")
                    return plan
                log(f"Gemini {model}: reply was not a usable script (attempt {attempt + 1})")
            except Exception as exc:  # noqa: BLE001
                log(f"Gemini {model} failed: {str(exc)[:160]}")
    return None


def llm_plan(topic: str, points: int, cfg: dict, token: str):
    """Hugging Face hosted chat model (needs HF_TOKEN). Returns a plan dict or None."""
    body = {
        "model": cfg.get("model", "Qwen/Qwen2.5-72B-Instruct"),
        "messages": [{"role": "system", "content": SCRIPT_SYSTEM},
                     {"role": "user", "content": script_prompt(topic, points)}],
        "max_tokens": 3000,
        "temperature": 0.7,
    }
    req = urllib.request.Request(
        cfg.get("endpoint", "https://router.huggingface.co/v1/chat/completions"),
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=cfg.get("timeout_seconds", 60)) as resp:
        data = json.load(resp)
    return parse_plan(data["choices"][0]["message"]["content"], points)


def build_plan(topic: str, fmt: str, points: int, tools: dict, hf_token: str,
               gemini_key: str = "") -> dict:
    plan, source = None, "template"
    g_cfg, llm_cfg = tools.get("gemini", {}), tools.get("llm", {})
    if gemini_key and g_cfg.get("enabled", True):
        log("writing script with Gemini ...")
        try:
            plan = gemini_plan(topic, points, g_cfg, gemini_key)
            source = "gemini" if plan else source
        except Exception as exc:  # noqa: BLE001
            log(f"Gemini planning failed ({exc})")
    if plan is None and hf_token and llm_cfg.get("enabled"):
        log("writing script with Hugging Face LLM ...")
        try:
            plan = llm_plan(topic, points, llm_cfg, hf_token)
            source = "huggingface" if plan else source
        except Exception as exc:  # noqa: BLE001
            log(f"LLM planning failed ({exc})")
    if plan is None:
        log("no AI script available: using the built-in Hindi template "
            "(add GEMINI_API_KEY for much better scripts)")
        plan = template_plan(topic, points)
    plan["title"] = plan.get("title") or f"{short(topic, 60)} | {CHANNEL}"
    plan["summary"] = plan.get("summary") or f"{short(topic, 80)} को आसान हिंदी में समझें।"
    plan["topic"], plan["format"], plan["script_source"] = topic, fmt, source
    for i, sc in enumerate(plan["scenes"]):
        sc["id"] = i
        sc.setdefault("image_prompt", sc.get("broll_prompt", ""))
        sc.setdefault("bullets", [])
    return plan


# --------------------------------------------------------------------------
# 2. Voiceover
# --------------------------------------------------------------------------
async def _edge_save(text: str, voice: str, rate: str, path: Path) -> None:
    import edge_tts
    await asyncio.wait_for(edge_tts.Communicate(text, voice, rate=rate).save(str(path)), 60)


def synth_voice(text: str, path: Path, cfg: dict) -> bool:
    voices = [cfg.get("voice", "hi-IN-MadhurNeural"), cfg.get("backup_voice", "hi-IN-SwaraNeural")]
    rate = cfg.get("rate", "+0%")
    for voice in voices:
        for attempt in range(1, 4):
            try:
                asyncio.run(_edge_save(text, voice, rate, path))
                if path.exists() and path.stat().st_size > 1000:
                    return True
            except Exception as exc:  # noqa: BLE001
                log(f"edge-tts {voice} attempt {attempt} failed: {exc}")
                time.sleep(1.5)
    return False


def make_silence(path: Path, seconds: float) -> None:
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-t", f"{seconds:.2f}", "-c:a", "libmp3lame", "-b:a", "128k", path])


def split_sentences(text: str) -> list:
    parts = [x.strip() for x in re.split(r"(?<=[।.?!])\s+", text) if x.strip()]
    return parts or [text.strip()]


def synth_scene_audio(narration: str, out_wav: Path, work: Path, idx: int, cfg: dict):
    """Speak each sentence separately and join with short pauses (more natural pacing).

    Returns (total_seconds, segments) with segments = [(sentence, offset, duration)].
    Failed sentences become silence so the scene still gets its full length."""
    gap = float(cfg.get("sentence_gap_seconds", 0.3))
    gap_wav = work / f"gap_{idx:02d}.wav"
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{gap:.2f}",
         "-c:a", "pcm_s16le", gap_wav])
    sentences = split_sentences(narration)
    parts, segments, offset = [], [], 0.0
    for k, sent in enumerate(sentences):
        mp3 = work / f"s_{idx:02d}_{k:02d}.mp3"
        wav = work / f"s_{idx:02d}_{k:02d}.wav"
        if synth_voice(sent, mp3, cfg):
            run(["ffmpeg", "-y", "-i", mp3, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", wav])
        else:
            est = max(1.5, len(sent) / 13)
            log(f"voice failed for one sentence, using {est:.1f}s of silence")
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                 "-t", f"{est:.2f}", "-c:a", "pcm_s16le", wav])
        dur = probe_duration(wav)
        segments.append((sent, offset, dur))
        parts.append(wav)
        offset += dur
        if k < len(sentences) - 1:
            parts.append(gap_wav)
            offset += gap
    list_file = work / f"audio_{idx:02d}.txt"
    list_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", out_wav])
    return probe_duration(out_wav), segments


# --------------------------------------------------------------------------
# 3. Visuals: Pillow slides
# --------------------------------------------------------------------------
FONT_CANDIDATES = {
    False: [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagariUI-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Regular.ttf",
    ],
    True: [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansDevanagariUI-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansDevanagari-Bold.ttf",
    ],
}
DEJAVU = {False: "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
          True: "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"}


@lru_cache(maxsize=None)
def find_font(bold: bool) -> str:
    """Devanagari-capable font first (Noto), DejaVu only as a last resort."""
    for cand in FONT_CANDIDATES[bold]:
        if os.path.exists(cand):
            return cand
    try:
        style = "Bold" if bold else "Regular"
        out = run(["fc-match", "-f", "%{file}", f"Noto Sans Devanagari:style={style}"],
                  check=False).stdout.strip()
        if out and os.path.exists(out) and "evanagari" in out:
            return out
    except Exception:  # noqa: BLE001
        pass
    for cand in (DEJAVU[bold], DEJAVU[False]):
        if os.path.exists(cand):
            log("WARNING: Noto Sans Devanagari not found; Hindi text may render as boxes")
            return cand
    raise RuntimeError("no usable font found (install fonts-noto-core)")


@lru_cache(maxsize=None)
def load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    return ImageFont.truetype(find_font(bold), size, layout_engine=engine)


LATIN_CANDIDATES = {
    False: ["/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
            "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttf"],
    True: ["/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
           "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttf"],
}
DEVA_RE = re.compile(r"[\u0900-\u097F\u200c\u200d]")


@lru_cache(maxsize=None)
def find_latin_font(bold: bool) -> str:
    """Noto Sans (Latin) has the English letters that Noto Sans Devanagari lacks."""
    for cand in LATIN_CANDIDATES[bold]:
        if os.path.exists(cand):
            return cand
    try:
        out = run(["fc-match", "-f", "%{file}", f"Noto Sans:style={'Bold' if bold else 'Regular'}"],
                  check=False).stdout.strip()
        if out and os.path.exists(out):
            return out
    except Exception:  # noqa: BLE001
        pass
    return DEJAVU[bold] if os.path.exists(DEJAVU[bold]) else DEJAVU[False]


@lru_cache(maxsize=None)
def load_latin_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(find_latin_font(bold), size)


class MixedFont:
    """Draws Hindi with the Devanagari font and English/digits with a Latin font,
    so neither shows up as empty boxes."""

    def __init__(self, bold: bool, size: int):
        self.size = size
        self.deva = load_font(bold, size)
        self.latin = load_latin_font(bold, size)

    @staticmethod
    def runs(text: str):
        out, cur, buf = [], None, ""
        for ch in text:
            if DEVA_RE.match(ch):
                kind = "d"
            elif ch.isspace() or (not ch.isalnum() and ord(ch) < 0x2000):
                kind = cur or "l"                      # spaces/punctuation follow the previous run
            else:
                kind = "l"
            if kind != cur and buf:
                out.append((cur, buf))
                buf = ""
            cur = kind
            buf += ch
        if buf:
            out.append((cur, buf))
        return out

    def _font(self, kind: str):
        return self.deva if kind == "d" else self.latin

    def getlength(self, text: str) -> float:
        return sum(self._font(k).getlength(t) for k, t in self.runs(text))

    def draw(self, draw: ImageDraw.ImageDraw, x: float, y: float, text: str, fill) -> None:
        baseline = y + self.deva.getmetrics()[0]
        for kind, chunk in self.runs(text):
            font = self._font(kind)
            draw.text((x, baseline), chunk, font=font, fill=fill, anchor="ls")
            x += font.getlength(chunk)


def wrap_text(text: str, font, max_w: int) -> list:
    words, lines, cur = text.split(), [], ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if font.getlength(trial) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def fit_text(text, bold, start, minimum, max_w, max_lines):
    size = start
    while True:
        font = MixedFont(bold, size)
        lines = wrap_text(text, font, max_w)
        if len(lines) <= max_lines or size <= minimum:
            return font, lines
        size -= 4


def make_background(path: Path, W: int, H: int, idx: int) -> None:
    """Dark gradient with a soft blue glow. Rendered 1.25x so zoompan stays sharp."""
    bw, bh = int(W * 1.25) // 2 * 2, int(H * 1.25) // 2 * 2
    sw, sh = bw // 4, bh // 4
    grad = Image.linear_gradient("L").resize((sw, sh))
    top, bottom = (10, 11, 14), (18, 20, 26)
    base = Image.merge("RGB", [
        grad.point(lambda v, a=top[c], b=bottom[c]: int(a + (b - a) * v / 255)) for c in range(3)
    ])
    glow_mask = Image.new("L", (sw, sh), 0)
    cx = [0.25, 0.75, 0.5, 0.2][idx % 4]
    cy = [0.28, 0.35, 0.7, 0.62][idx % 4]
    r = int(min(sw, sh) * 0.42)
    ImageDraw.Draw(glow_mask).ellipse(
        (cx * sw - r, cy * sh - r, cx * sw + r, cy * sh + r), fill=120)
    glow_mask = glow_mask.filter(ImageFilter.GaussianBlur(r * 0.55))
    base = Image.composite(Image.new("RGB", (sw, sh), (46, 78, 150)), base, glow_mask)
    big = base.resize((bw, bh), Image.BICUBIC)
    # fine noise avoids banding in dark gradients after H.264 compression
    noise = Image.effect_noise((bw, bh), 10).convert("RGB")
    Image.blend(big, noise, 0.015).save(path)


def bullet_geometry(W: int, H: int, vertical: bool) -> dict:
    """Shared layout for the 'key points appear one by one' slide."""
    if vertical:
        rect = (70, int(H * 0.10), W - 70, int(H * 0.68))
        top = rect[1]
        return {"rect": rect, "title_top": top + 60, "title": (72, 46, 2), "divider": top + 300,
                "y0": top + 370, "avail": rect[3] - 100 - (top + 370), "text": (56, 38, 2)}
    rect = (150, int(H * 0.09), W - 150, int(H * 0.72))
    top = rect[1]
    return {"rect": rect, "title_top": top + 36, "title": (56, 40, 1), "divider": top + 150,
            "y0": top + 205, "avail": rect[3] - 90 - (top + 205), "text": (48, 34, 1)}


def make_card(path: Path, scene: dict, W: int, H: int, vertical: bool, alpha: int,
              compact: bool = False, bullets_mode: bool = False) -> None:
    """Transparent PNG with a glassmorphic card, text and watermark.

    compact=False: big centred card (plain gradient background).
    compact=True : smaller lower panel so an AI image / B-roll stays visible.
    bullets_mode : title only; the key points are separate layers that fade in over time.
    """
    if bullets_mode:
        g = bullet_geometry(W, H, vertical)
        rect, radius = g["rect"], 48
    elif compact:
        if vertical:
            rect = (60, int(H * 0.44), W - 60, int(H * 0.695))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 68, 44, 2, 44, 32, 2
        else:
            rect = (120, int(H * 0.46), W - 120, int(H * 0.80))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 62, 40, 1, 42, 32, 2
        gap, reserve, radius = 22, 84, 40
    else:
        if vertical:
            rect = (70, int(H * 0.10), W - 70, int(H * 0.68))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 88, 52, 3, 58, 38, 5
        else:
            rect = (150, int(H * 0.09), W - 150, int(H * 0.72))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 78, 48, 2, 54, 36, 3
        gap, reserve, radius = 44, 110, 48
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(rect, radius, outline=(92, 140, 255, 235), width=8)
    layer = Image.alpha_composite(layer, glow.filter(ImageFilter.GaussianBlur(24)))

    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle(rect, radius, fill=(14, 16, 22, alpha))
    draw.rounded_rectangle(rect, radius, outline=(170, 196, 255, 150), width=2)

    if bullets_mode:
        ts, tm, tl = g["title"]
        t_font, t_lines_ = fit_text(scene["title"], True, ts, tm, (rect[2] - rect[0]) - 120, tl)
        y = g["title_top"]
        for line in t_lines_:
            t_font.draw(draw, (W - t_font.getlength(line)) / 2, y, line, (255, 255, 255, 255))
            y += int(t_font.size * 1.5)
        draw.rounded_rectangle(((W - 120) // 2, g["divider"], (W + 120) // 2, g["divider"] + 4), 2,
                               fill=(110, 155, 255, 255))
    else:
        max_w = (rect[2] - rect[0]) - 120
        t_font, t_lines_ = fit_text(scene["title"], True, t_start, t_min, max_w, t_lines)
        b_font, b_lines_ = fit_text(scene["on_screen_text"], False, b_start, b_min, max_w, b_lines)
        t_lh, b_lh = int(t_font.size * 1.5), int(b_font.size * 1.5)
        block_h = len(t_lines_) * t_lh + gap + 4 + gap + len(b_lines_) * b_lh
        area_top, area_bottom = rect[1], rect[3] - reserve
        y = area_top + max(18, (area_bottom - area_top - block_h) // 2)
        for line in t_lines_:
            t_font.draw(draw, (W - t_font.getlength(line)) / 2, y, line, (255, 255, 255, 255))
            y += t_lh
        y += gap
        draw.rounded_rectangle(((W - 120) // 2, y, (W + 120) // 2, y + 4), 2, fill=(110, 155, 255, 255))
        y += 4 + gap
        for line in b_lines_:
            b_font.draw(draw, (W - b_font.getlength(line)) / 2, y, line, (206, 214, 232, 255))
            y += b_lh

    small = compact and not bullets_mode
    w_font = MixedFont(False, 32 if small else 34)
    wm_w = w_font.getlength(HANDLE)
    w_font.draw(draw, (W - wm_w) / 2, rect[3] - (62 if small else 78), HANDLE, (150, 175, 235, 230))
    layer.save(path)


def make_bullet_layers(prefix: Path, bullets: list, W: int, H: int, vertical: bool) -> list:
    """One transparent PNG per key point (numbered badge + text); they fade in one by one."""
    g = bullet_geometry(W, H, vertical)
    rect = g["rect"]
    slot = g["avail"] / max(len(bullets), 3)
    ts, tmin, tlines = g["text"]
    x_badge = rect[0] + 70
    x_text = x_badge + 56 + 28
    max_w = rect[2] - 60 - x_text
    paths = []
    for k, text in enumerate(bullets):
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        cy = g["y0"] + slot * k + slot / 2
        draw.ellipse((x_badge, cy - 28, x_badge + 56, cy + 28), fill=(92, 140, 255, 255))
        nf = MixedFont(True, 32)
        num = str(k + 1)
        nf.draw(draw, x_badge + 28 - nf.getlength(num) / 2, cy - 24, num, (8, 12, 24, 255))
        font, lines = fit_text(text, False, ts, tmin, max_w, tlines)
        lh = int(font.size * 1.5)
        y = cy - len(lines) * lh / 2
        for line in lines:
            font.draw(draw, x_text, y, line, (234, 238, 248, 255))
            y += lh
        path = Path(f"{prefix}_{k}.png")
        layer.save(path)
        paths.append(path)
    return paths


def make_background_from_image(img: Image.Image, path: Path, W: int, H: int) -> None:
    """Cover-crop an AI image to 1.25x frame size (room for zoom/pan), darken for legibility."""
    bw, bh = int(W * 1.25) // 2 * 2, int(H * 1.25) // 2 * 2
    fitted = ImageOps.fit(img.convert("RGB"), (bw, bh), Image.LANCZOS)
    fitted = ImageEnhance.Brightness(fitted).enhance(0.82)
    fitted = ImageEnhance.Color(fitted).enhance(1.05)
    shade = Image.linear_gradient("L").resize((bw, bh)).point(lambda v: int(v * 0.62))
    fitted.paste((0, 0, 0), (0, 0, bw, bh), shade)          # darker towards the bottom
    fitted.save(path)


# --------------------------------------------------------------------------
# 3b. Hugging Face helpers (B-roll, optional BGM)
# --------------------------------------------------------------------------
def fill_placeholders(value, mapping: dict):
    if isinstance(value, str):
        if value in mapping:
            return mapping[value]
        out = value
        for key, val in mapping.items():
            out = out.replace(key, str(val))
        return out
    if isinstance(value, dict):
        return {k: fill_placeholders(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [fill_placeholders(v, mapping) for v in value]
    return value


def find_media(result, exts):
    """Find a local media path inside whatever a Gradio endpoint returned."""
    if isinstance(result, (str, Path)):
        s = str(result)
        return s if s.lower().endswith(exts) and os.path.exists(s) else None
    if isinstance(result, dict):
        for v in result.values():
            found = find_media(v, exts)
            if found:
                return found
    if isinstance(result, (list, tuple)):
        for v in result:
            found = find_media(v, exts)
            if found:
                return found
    return None


def call_space(cfg: dict, mapping: dict, exts, hf_token: str):
    """Call a Gradio Space with timeout + retries. Returns a local file path or None."""
    from gradio_client import Client

    space = cfg["space"]
    args = fill_placeholders(cfg.get("args", []), mapping)
    params = fill_placeholders(cfg.get("params", {}), mapping)
    timeout = cfg.get("timeout_seconds", 60)

    def attempt():
        try:
            client = Client(space, token=hf_token) if hf_token else Client(space)
        except TypeError:                              # older gradio_client
            client = Client(space, hf_token=hf_token) if hf_token else Client(space)
        return client.predict(*args, api_name=cfg.get("api_name"), **params)

    last = None
    for n in range(cfg.get("retries", 1) + 1):
        try:
            result = run_with_timeout(attempt, timeout)
            path = find_media(result, exts)
            if path:
                return path
            last = RuntimeError(f"no media in result: {str(result)[:120]}")
        except Exception as exc:  # noqa: BLE001
            last = exc
        log(f"{space} attempt {n + 1} failed: {str(last)[:160]}")
    return None


# --------------------------------------------------------------------------
# 3b-2. AI images (one per scene)
# --------------------------------------------------------------------------
IMAGE_ERRORS: list = []


def _fetch_gemini_image(provider: dict, prompt: str, timeout: float, key: str):
    """Gemini image model through the same free API key used for scripts."""
    if not key:
        return None
    model = provider.get("model", "gemini-2.5-flash-image")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]}}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    for part in data["candidates"][0]["content"]["parts"]:
        blob = part.get("inlineData") or part.get("inline_data")
        if blob and blob.get("data"):
            import base64
            img = Image.open(io.BytesIO(base64.b64decode(blob["data"])))
            img.load()
            return img.convert("RGB")
    raise RuntimeError("Gemini returned no image")


def _fetch_image(provider: dict, prompt: str, w: int, h: int, seed: int,
                 timeout: float, hf_token: str, gemini_key: str = ""):
    kind = provider.get("type", "get")
    if kind == "gemini":
        return _fetch_gemini_image(provider, prompt, timeout, gemini_key)
    if kind == "openai_images":          # OpenAI-style images API (e.g. Hugging Face router -> together)
        if not hf_token:
            return None
        body = {"model": provider.get("model"), "prompt": prompt, "n": 1, "width": w, "height": h,
                "steps": provider.get("steps", 4), "response_format": "b64_json"}
        req = urllib.request.Request(
            provider["url"], data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {hf_token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            item = json.load(resp)["data"][0]
        if item.get("b64_json"):
            raw = base64.b64decode(item["b64_json"])
        else:
            with urllib.request.urlopen(item["url"], timeout=timeout) as resp:
                raw = resp.read()
        img = Image.open(io.BytesIO(raw))
        img.load()
        return img.convert("RGB")
    url = (provider["url"].replace("{prompt}", urllib.parse.quote(prompt))
           .replace("{width}", str(w)).replace("{height}", str(h)).replace("{seed}", str(seed)))
    headers = {"User-Agent": "Mozilla/5.0 ExplainByAashuStudio"}
    data = None
    if kind == "hf_post":
        if not hf_token:
            return None
        headers.update({"Authorization": f"Bearer {hf_token}", "Content-Type": "application/json",
                        "Accept": "image/png"})
        data = json.dumps({"inputs": prompt, "parameters": {"width": w, "height": h}}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    img = Image.open(io.BytesIO(raw))
    img.load()
    if min(img.size) < 256:
        raise RuntimeError("image too small")
    return img.convert("RGB")


def generate_image(prompt: str, seed: int, vertical: bool, cfg: dict, hf_token: str,
                   gemini_key: str = ""):
    """Try each provider (free, no key first). Returns a PIL image or None."""
    w, h = cfg.get("gen_size_vertical" if vertical else "gen_size_horizontal",
                   [768, 1344] if vertical else [1344, 768])
    full_prompt = f"{prompt}. {cfg.get('style_suffix', '')}".strip()
    timeout = cfg.get("timeout_seconds", 60)
    providers = [p for p in cfg.get("providers", []) if p.get("enabled", True)]
    for round_no in range(cfg.get("retries", 1) + 1):
        for provider in providers:
            try:
                img = run_with_timeout(
                    lambda pr=provider: _fetch_image(pr, full_prompt, w, h, seed, timeout, hf_token,
                                                     gemini_key),
                    timeout + 15)
                if img is not None:
                    log(f"AI image ok via {provider.get('name', 'provider')}")
                    return img
            except Exception as exc:  # noqa: BLE001
                log(f"image via {provider.get('name', 'provider')} failed: {str(exc)[:140]}")
                IMAGE_ERRORS.append(f"{provider.get('name', 'provider')}: {str(exc)[:70]}")
        if round_no < cfg.get("retries", 1):
            time.sleep(cfg.get("retry_wait_seconds", 8))
    return None


# --------------------------------------------------------------------------
# 3c. Scene video
# --------------------------------------------------------------------------
def ff_scene(idx, dur, audio, bg_png, card_png, broll, W, H, out, mode, layers=()):
    """Render one scene. mode: 'normal' (motion / B-roll) or 'static' (bare minimum).
    layers: [(png, start_seconds)] key-point overlays that fade in at their start time."""
    n = max(int(round(dur * FPS)), 2)
    fade_out_at = max(dur - FADE, 0)
    cmd = ["ffmpeg", "-y"]
    if broll:
        cmd += ["-stream_loop", "-1", "-t", f"{dur:.3f}", "-i", broll]
        bg_chain = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                    f"boxblur=10:2,eq=brightness=-0.12:saturation=0.9,fps={FPS},setsar=1[bg]")
    elif mode == "static":
        cmd += ["-loop", "1", "-t", f"{dur:.3f}", "-i", bg_png]
        bg_chain = f"[0:v]scale={W}:{H},fps={FPS},setsar=1[bg]"
    else:
        cmd += ["-i", bg_png]
        cy = "y='ih/2-(ih/zoom/2)'"
        motions = [
            f"z='min(zoom+0.0007,1.2)':x='iw/2-(iw/zoom/2)':{cy}",                    # push in
            f"z='if(eq(on,1),1.2,max(zoom-0.0007,1.0))':x='iw/2-(iw/zoom/2)':{cy}",   # pull out
            f"z=1.18:x='(iw-iw/zoom)*on/{n}':{cy}",                                   # pan right
            f"z=1.18:x='(iw-iw/zoom)*(1-on/{n})':{cy}",                               # pan left
        ]
        bg_chain = f"[0:v]zoompan={motions[idx % 4]}:d={n}:s={W}x{H}:fps={FPS},setsar=1[bg]"
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", card_png, "-i", audio]
    for png, _ in layers:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", png]

    # panel fades in while sliding up ~40px; each key point fades in and slides up ~30px
    graph = (f"{bg_chain};"
             "[1:v]format=rgba,fade=t=in:st=0.15:d=0.5:alpha=1[cd];"
             "[bg][cd]overlay=x=0:y='40*pow(max(0,1-t/0.6),2)':format=auto[v0];")
    last = "v0"
    for k, (_, ts) in enumerate(layers):
        graph += (f"[{3 + k}:v]format=rgba,fade=t=in:st={ts:.3f}:d=0.4:alpha=1[l{k}];"
                  f"[{last}][l{k}]overlay=x=0:"
                  f"y='30*pow(min(1,max(0,1-(t-{ts:.3f})/0.5)),2)':format=auto[v{k + 1}];")
        last = f"v{k + 1}"
    graph += (f"[{last}]fade=t=in:st=0:d={FADE},fade=t=out:st={fade_out_at:.3f}:d={FADE},"
              "format=yuv420p[v];"
              f"[2:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={dur:.3f},"
              f"afade=t=in:st=0:d=0.04,afade=t=out:st={max(dur - 0.1, 0):.3f}:d=0.1[a]")
    cmd += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
            "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", out]
    run(cmd)


def build_scene_video(idx, dur, audio, bg_png, card_png, broll, W, H, out, layers=()):
    attempts = []
    if broll:
        attempts.append((broll, "normal", ()))
    attempts += [(None, "normal", tuple(layers))]
    if layers:
        attempts.append((None, "normal", ()))
    attempts.append((None, "static", ()))
    for clip, mode, lay in attempts:
        try:
            ff_scene(idx, dur, audio, bg_png, card_png, clip, W, H, out, mode, lay)
            return
        except Exception as exc:  # noqa: BLE001
            log(f"scene {idx} render ({'b-roll' if clip else mode}, {len(lay)} layers) failed: "
                f"{str(exc)[:300]}")
    raise RuntimeError(f"scene {idx} could not be rendered")


# --------------------------------------------------------------------------
# 4. Captions
# --------------------------------------------------------------------------
def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def make_cues(scene_segments, max_words):
    """Caption cues from the real start/length of every spoken sentence."""
    cues = []
    for scene_start, segments in scene_segments:
        for sent, offset, dur in segments:
            words = sent.split()
            chunks = [" ".join(words[k:k + max_words]) for k in range(0, len(words), max_words)] or [sent]
            total = sum(len(c) for c in chunks) or 1
            t = scene_start + offset
            for chunk in chunks:
                d = dur * len(chunk) / total
                cues.append((t, t + d - 0.02, chunk))
                t += d
    return cues


def write_srt(path: Path, cues) -> None:
    lines = []
    for i, (a, b, text) in enumerate(cues, 1):
        lines += [str(i), f"{srt_time(a)} --> {srt_time(b)}", text, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------
# 5. Background music + final render
# --------------------------------------------------------------------------
def make_ambient_bgm(path: Path, seconds: float) -> None:
    """Soft Am-chord pad generated with FFmpeg only (no downloads)."""
    d = f"{seconds + 2:.2f}"
    expr = ("0.30*sin(2*PI*110*t)+0.20*sin(2*PI*220*t)+0.15*sin(2*PI*261.63*t)"
            "+0.12*sin(2*PI*329.63*t)")
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={d}",
         "-af", ("lowpass=f=1400,tremolo=f=0.18:d=0.45,aecho=0.8:0.7:500|800:0.35|0.25,"
                 "pan=stereo|c0=c0|c1=c0,afade=t=in:d=2,afade=t=out:st="
                 f"{max(seconds - 1, 0):.2f}:d=3"),
         path])


def try_hf_bgm(tools, seconds, work: Path, hf_token):
    cfg = tools.get("bgm_primary", {})
    if not cfg.get("enabled"):
        return None
    log("trying Hugging Face music ...")
    mapping = {"{prompt}": "calm ambient lo-fi background music, soft, no vocals",
               "{duration}": int(min(seconds, 30))}
    found = call_space(cfg, mapping, (".wav", ".mp3", ".flac", ".ogg"), hf_token)
    if not found:
        return None
    dest = work / "bgm_hf.wav"
    run(["ffmpeg", "-y", "-i", found, "-ar", "48000", "-ac", "2", dest])
    return dest


def final_render(concat: Path, out_dir: Path, out_path: Path, W, H, vertical,
                 burn: bool, bgm, total: float) -> None:
    """Try the requested options first, then progressively simpler ones."""
    combos = []
    for combo in [(burn, bgm is not None), (burn, False), (False, bgm is not None), (False, False)]:
        if combo not in combos:
            combos.append(combo)

    # libass sizes subtitles on a 288-line canvas, so pixel values are scaled by 288/H
    px_size, px_margin_v, px_outline = (54, 300, 4) if vertical else (46, 70, 4)
    k = 288.0 / H
    style = (f"FontName=Noto Sans Devanagari,FontSize={px_size * k:.2f},Bold=1,"
             "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H80000000,"
             f"BorderStyle=1,Outline={px_outline * k:.2f},Shadow={2 * k:.2f},Alignment=2,"
             f"MarginV={round(px_margin_v * k)},MarginL={round(60 * k)},MarginR={round(60 * k)}")
    for use_burn, use_bgm in combos:
        cmd = ["ffmpeg", "-y", "-i", concat]
        if use_bgm:
            cmd += ["-stream_loop", "-1", "-i", bgm]
        vf = (f"[0:v]subtitles=captions.srt:original_size={W}x{H}:force_style='{style}'[v]"
              if use_burn else "[0:v]null[v]")
        if use_bgm:
            af = ("[0:a]aresample=48000[a0];[1:a]aresample=48000,volume=-20dB[b];"
                  "[a0][b]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[am];"
                  "[am]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
        else:
            af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
        cmd += ["-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]",
                "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k",
                "-ar", "48000", "-movflags", "+faststart", out_path]
        try:
            run(cmd, cwd=out_dir)          # cwd lets the subtitles filter use a plain filename
            log(f"final render ok (captions={use_burn}, bgm={use_bgm})")
            return
        except Exception as exc:  # noqa: BLE001
            log(f"final render (captions={use_burn}, bgm={use_bgm}) failed: {str(exc)[:400]}")
    raise RuntimeError("final render failed with every fallback")


# --------------------------------------------------------------------------
# 6. SEO
# --------------------------------------------------------------------------
def build_seo(plan: dict, vertical: bool) -> dict:
    topic = plan["topic"]
    tags = []

    def add(tag: str):
        tag = re.sub(r"[^\w\u0900-\u097F]", "", tag.lstrip("#"))
        if tag and f"#{tag}".lower() not in [t.lower() for t in tags]:
            tags.append(f"#{tag}")

    for t in plan.get("hashtags", []):
        add(t)
    for word in re.split(r"\s+", topic):
        # skip filler words like "hai", "ka", "kaise"; keep acronyms (UPI) and longer words
        if word.isupper() or len(word) > 5:
            add(word)
    generic = [CHANNEL, "Hindi", "Explained", "Education", "Learn", "HindiExplainer",
               "Knowledge", "Shorts" if vertical else "YouTube", "Facts", "Trending"]
    for g in generic:
        add(g)
    seo = {
        "title": short(plan.get("title") or topic, 95),
        "description": (f"{plan.get('summary') or topic}\n"
                        f"ऐसे और वीडियो के लिए {HANDLE} को सब्सक्राइब करें।"),
        "hashtags": tags[:10],
    }
    return seo


def write_release_body(path: Path, seo: dict, topic: str, notes: dict = None) -> None:
    """Human-readable notes + hidden JSON blocks the web app reads (avoids CORS on assets)."""
    def pack(obj) -> str:
        blob = json.dumps(obj, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e")
        return blob.replace("--", "-\\u002d")

    text = (f"**{seo['title']}**\n\n{seo['description']}\n\n{' '.join(seo['hashtags'])}\n\n"
            f"Topic: {topic}\n\n<!--SEO_JSON {pack(seo)} -->\n<!--NOTES {pack(notes or {})} -->\n")
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(description="ExplainByAashu cloud video builder")
    p.add_argument("--topic", required=True)
    p.add_argument("--format", default="9:16", choices=["9:16", "16:9"])
    p.add_argument("--points", type=int, default=3)
    p.add_argument("--use-hf", type=str2bool, nargs="?", const=True, default=False)
    p.add_argument("--ai-images", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--burn-captions", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--add-bgm", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--output-dir", default="dist")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    topic = " ".join(args.topic.split())
    if not topic:
        log("topic is empty")
        return 2
    points = min(5, max(3, args.points))
    vertical = args.format == "9:16"
    W, H = (1080, 1920) if vertical else (1920, 1080)
    hf_token = os.environ.get("HF_TOKEN", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    tools = load_tools()

    out_dir = Path(args.output_dir).resolve()
    work = out_dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    if not features.check("raqm"):
        log("WARNING: Pillow has no libraqm; Hindi conjuncts may render incorrectly "
            "(install libraqm0)")

    # 1. plan
    plan = build_plan(topic, args.format, points, tools, hf_token, gemini_key)
    (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    scenes = plan["scenes"]

    # 2 + 3. per-scene voice, visuals, video
    tts_cfg = tools.get("tts_fallback", {})
    hf_cfg = tools.get("broll_primary", {})
    hf_on = bool(args.use_hf and hf_cfg.get("enabled"))
    hf_fail_streak, hf_limit = 0, hf_cfg.get("max_consecutive_failures", 2)
    gw, gh = hf_cfg.get("gen_size_vertical" if vertical else "gen_size_horizontal",
                        [512, 704] if vertical else [704, 512])

    img_cfg = tools.get("image_gen", {})
    ai_on = bool(args.ai_images and img_cfg.get("enabled", True))
    img_fail_streak, img_limit = 0, img_cfg.get("max_consecutive_failures", 2)
    ai_count = 0

    scene_files, scene_segments, cursor = [], [], 0.0
    for i, sc in enumerate(scenes):
        log(f"scene {i + 1}/{len(scenes)}: {sc['title']}")
        audio = work / f"scene_{i:02d}.wav"
        audio_dur, segments = synth_scene_audio(sc["narration"], audio, work, i, tts_cfg)
        dur = round((audio_dur + SCENE_PAD) * FPS) / FPS

        broll = None
        if hf_on and hf_fail_streak < hf_limit:
            log("requesting B-roll from Hugging Face ...")
            mapping = {"{prompt}": sc["broll_prompt"], "{width}": gw, "{height}": gh,
                       "{duration}": hf_cfg.get("duration_seconds", 2)}
            try:
                found = call_space(hf_cfg, mapping, (".mp4", ".webm", ".mov"), hf_token)
            except Exception as exc:  # noqa: BLE001
                log(f"B-roll error: {exc}")
                found = None
            if found:
                broll = str(work / f"broll_{i:02d}.mp4")
                shutil.copy(found, broll)
                hf_fail_streak = 0
            else:
                hf_fail_streak += 1
                if hf_fail_streak >= hf_limit:
                    log("Hugging Face B-roll keeps failing; using animated slides for the rest")

        ai_img = None
        if not broll and ai_on and img_fail_streak < img_limit:
            log("generating AI image for this scene ...")
            ai_img = generate_image(sc.get("image_prompt") or sc["broll_prompt"],
                                    13 + i * 7, vertical, img_cfg, hf_token, gemini_key)
            if ai_img is not None:
                img_fail_streak = 0
                ai_count += 1
            else:
                img_fail_streak += 1
                if img_fail_streak >= img_limit:
                    log("AI images keep failing; using styled slides for the rest")

        bg_png, card_png = work / f"bg_{i:02d}.png", work / f"card_{i:02d}.png"
        if ai_img is not None:
            make_background_from_image(ai_img, bg_png, W, H)
        else:
            make_background(bg_png, W, H, i)
        has_visual = bool(broll or ai_img is not None)
        bullets = [] if has_visual else sc.get("bullets", [])
        use_bullets = len(bullets) >= 2
        make_card(card_png, sc, W, H, vertical, alpha=175 if has_visual else 205,
                  compact=has_visual, bullets_mode=use_bullets)
        layers = []
        if use_bullets:
            paths = make_bullet_layers(work / f"bul_{i:02d}", bullets, W, H, vertical)
            nb = len(paths)
            for k, pth in enumerate(paths):
                if len(segments) >= nb:      # appear together with their sentence
                    ts = max(0.9, segments[k * len(segments) // nb][1] + 0.1)
                else:                        # spread evenly over the narration
                    ts = 0.9 + k * max(audio_dur - 1.4, 1.0) / nb
                layers.append((str(pth), min(ts, max(dur - 0.8, 0.5))))

        scene_mp4 = work / f"scene_{i:02d}.mp4"
        build_scene_video(i, dur, audio, bg_png, card_png, broll, W, H, scene_mp4, layers)
        scene_files.append(scene_mp4)
        scene_segments.append((cursor, segments))
        cursor += dur
    total = cursor
    log(f"visuals: {ai_count} AI images, {len(scenes) - ai_count} other scenes")

    # 4. captions (always written; burned in only when requested)
    cues = make_cues(scene_segments, max_words=6 if vertical else 9)
    write_srt(out_dir / "captions.srt", cues)

    # concat scenes
    list_file = work / "concat.txt"
    list_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in scene_files), encoding="utf-8")
    concat = work / "concat.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", concat])

    # 5. background music
    bgm = None
    if args.add_bgm:
        try:
            if args.use_hf:
                bgm = try_hf_bgm(tools, total, work, hf_token)
            if bgm is None:
                bgm = work / "bgm.wav"
                make_ambient_bgm(bgm, total)
        except Exception as exc:  # noqa: BLE001
            log(f"background music skipped: {str(exc)[:200]}")
            bgm = None

    out_path = out_dir / "output.mp4"
    final_render(concat, out_dir, out_path, W, H, vertical, args.burn_captions, bgm, total)

    # 6. SEO
    seo = build_seo(plan, vertical)
    (out_dir / "seo.json").write_text(json.dumps(seo, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    notes = {"script": plan.get("script_source"), "images": f"{ai_count}/{len(scenes)}",
             "errors": list(dict.fromkeys(IMAGE_ERRORS))[:3]}
    write_release_body(out_dir / "release_body.md", seo, topic, notes)

    shutil.rmtree(work, ignore_errors=True)
    log(f"done: {out_path} ({out_path.stat().st_size / 1e6:.1f} MB, {probe_duration(out_path):.1f}s)")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001
        log(f"FATAL: {exc}")
        code = 1
    sys.stdout.flush()
    os._exit(code)      # daemon threads from timed-out Space calls must not block exit
