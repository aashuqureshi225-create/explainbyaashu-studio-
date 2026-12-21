#!/usr/bin/env python3
"""
ExplainByAashu Studio - cloud video orchestrator.

Runs inside GitHub Actions (ubuntu-latest). Pipeline:
  1. plan.json      script + storyboard (Gemini -> optional HF LLM -> Hindi template)
  2. voiceover      edge-tts (hi-IN-MadhurNeural), exact length measured with ffprobe
  3. visuals        AI images + optional HF B-roll + editorial diagram fallback + glass cards
  4. captions.srt   cleaned & timed from the real audio duration of every scene
  5. final render   fades, BGM bed at -23 dB, loudnorm, H.264/AAC MP4
  6. seo.json       title, description, 10 hashtags (+ release_body.md for the web app)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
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
SCENE_PAD = 0.35
FADE = 0.22

HINDI_TYPO_FIXES = {
    "प्यूफिल": "प्यूपिल",
    "कसी": "किसी",
    "वजियान": "विज्ञान",
    "इलेक्ट्रूर्किल": "इलेक्ट्रिकल",
    "ट्रांजिस्टरर": "ट्रांजिस्टर",
    "एक्सप्लेनबायआशु": "ExplainByAashu",
}


def log(msg: str) -> None:
    print(f"[studio] {msg}", flush=True)


def str2bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def clean_topic(topic: str) -> str:
    t = " ".join(str(topic).split())
    t = re.sub(r"^(describe|explain|tell me)\s+(about|of)?\s*", "", t, flags=re.I)
    t = re.sub(r"\btransitor\b", "transistor", t, flags=re.I)
    return t.strip() or " ".join(str(topic).split())


def fix_hindi_typos(text: str) -> str:
    out = str(text or "")
    for bad, good in HINDI_TYPO_FIXES.items():
        out = re.sub(rf"\b{re.escape(bad)}\b", good, out)
    return " ".join(out.split())


# --------------------------------------------------------------------------
# Generic helpers
# --------------------------------------------------------------------------
def run(cmd, cwd=None, check=True):
    cmd = [str(c) for c in cmd]
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd)[:160]}\n{proc.stderr[-1800:]}"
        )
    return proc


def probe_duration(path: Path) -> float:
    proc = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", path,
    ])
    return float(proc.stdout.strip())


def run_with_timeout(fn, timeout: float):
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
    ("{t} क्या है?", "{t}: बुनियादी बात",
     "सबसे पहले समझते हैं कि {t} असल में क्या है। इसे आसान भाषा में जानना बहुत जरूरी है, ताकि आगे की बातें साफ़ समझ आएं।"),
    ("यह क्यों जरूरी है?", "इसका फ़ायदा और असर",
     "अब सवाल आता है कि {t} हमारे लिए क्यों मायने रखता है। इसे जानने से रोज़मर्रा के फ़ैसले आसान और बेहतर हो जाते हैं।"),
    ("यह कैसे काम करता है?", "सरल तरीके से समझें",
     "आइए देखते हैं कि {t} अंदर से कैसे काम करता है। इसे छोटे-छोटे हिस्सों में बाँटकर समझना सबसे आसान रहता है।"),
    ("आम गलतियां", "इन गलतियों से बचें",
     "{t} के बारे में लोग अक्सर कुछ आम गलतियां कर देते हैं। इन पर ध्यान दें, तो आप बहुत सारा समय और मेहनत बचा सकते हैं।"),
    ("आगे क्या करें?", "आज से शुरुआत करें",
     "अब आप {t} की बुनियादी बातें जान चुके हैं। अगला कदम है इसे असल ज़िंदगी में आज़माना और लगातार सीखते रहना।"),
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
    }]
    for idx in POINT_PICKS[points]:
        title, onscreen, narr = POINT_TEMPLATES[idx]
        scenes.append({
            "kind": "point",
            "title": short(title.format(t=topic), 60),
            "on_screen_text": short(onscreen.format(t=topic), 70),
            "narration": narr.format(t=topic),
            "broll_prompt": f"{ascii_topic} {base_prompt}".strip(),
        })
    scenes.append({
        "kind": "outro",
        "title": "धन्यवाद",
        "on_screen_text": f"Subscribe to {HANDLE}",
        "narration": "अगर वीडियो पसंद आया हो, तो चैनल एक्सप्लेन बाय आशु को सब्सक्राइब ज़रूर करें। मिलते हैं अगले वीडियो में।",
        "broll_prompt": "glowing subscribe bell abstract dark background, soft blue light, no text",
    })
    return {
        "title": f"{short(topic, 60)} आसान हिंदी में | {CHANNEL}",
        "summary": f"{short(topic, 80)} को आसान हिंदी में समझें।",
        "hashtags": [],
        "scenes": scenes,
    }


SCRIPT_SYSTEM = (
    "You are a top Hindi YouTube scriptwriter for explainer videos. Write natural spoken Hindi "
    "in Devanagari with simple words and short sentences (common English words are fine where "
    "Indians use them). Reply with ONLY valid JSON, no markdown fences."
)


def script_prompt(topic: str, points: int) -> str:
    return (
        f"Topic: {topic}\n"
        f"Write a script for the channel {CHANNEL} with exactly {points + 2} scenes: "
        f"1 intro, {points} main points, 1 outro.\n"
        "Rules:\n"
        f"- Intro: open with a surprising question or fact about the topic, then welcome viewers to {CHANNEL}. 2 sentences.\n"
        "- Each main point: 3 sentences, about 35-45 words, with one concrete example or number.\n"
        f"- Outro: one-sentence recap, then ask viewers to like and subscribe to {HANDLE}. 2 sentences.\n"
        "- No emojis. Do not read out hashtags or web addresses.\n"
        "- image_prompt: a detailed English description of ONE clear visual (subject, setting, lighting), "
        "same art style in every scene, absolutely no text, letters, logos or real people's faces.\n"
        'JSON shape: {"title": "catchy Hindi/Hinglish YouTube title under 70 chars", '
        '"summary": "one Hindi sentence", "hashtags": ["#a", "...up to 10"], '
        '"scenes": [{"title": "short Hindi heading", "on_screen_text": "max 8 Hindi words", '
        '"narration": "spoken Hindi", "image_prompt": "English visual description"}]}'
    )


def parse_plan(content: str, points: int):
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
        img = sc.get("image_prompt") or sc.get("broll_prompt")
        if not isinstance(img, str) or not img.strip():
            img = "cinematic abstract dark background with soft blue light"
        clean.append({
            "kind": "intro" if i == 0 else ("outro" if i == len(scenes) - 1 else "point"),
            "title": short(fix_hindi_typos(sc["title"]), 60),
            "on_screen_text": short(fix_hindi_typos(sc["on_screen_text"]), 70),
            "narration": fix_hindi_typos(sc["narration"]),
            "image_prompt": short(img, 300),
            "broll_prompt": short(img, 200),
        })
    clean[-1]["on_screen_text"] = f"Subscribe to {HANDLE}"
    tags = plan.get("hashtags") if isinstance(plan.get("hashtags"), list) else []
    return {
        "title": short(fix_hindi_typos(plan.get("title") or ""), 90),
        "summary": short(fix_hindi_typos(plan.get("summary") or ""), 160),
        "hashtags": [str(t) for t in tags if isinstance(t, str)],
        "scenes": clean,
    }


def gemini_plan(topic: str, points: int, cfg: dict, key: str):
    body = {
        "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": script_prompt(topic, points)}]}],
        "generationConfig": {
            "temperature": 0.8,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json",
        },
    }
    models = cfg.get("models") or ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.1-flash-lite"]
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            with urllib.request.urlopen(req, timeout=cfg.get("timeout_seconds", 90)) as resp:
                data = json.load(resp)
            text = "".join(part.get("text", "") for part in data["candidates"][0]["content"]["parts"])
            plan = parse_plan(text, points)
            if plan:
                log(f"Gemini script ok via {model}")
                return plan
            log(f"Gemini {model}: reply was not a valid script")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="ignore")[:220]
            except Exception:  # noqa: BLE001
                pass
            log(f"Gemini {model} failed: HTTP {exc.code} {exc.reason} | {detail}")
        except Exception as exc:  # noqa: BLE001
            log(f"Gemini {model} failed: {str(exc)[:220]}")
    return None


def llm_plan(topic: str, points: int, cfg: dict, token: str):
    body = {
        "model": cfg.get("model", "Qwen/Qwen2.5-72B-Instruct"),
        "messages": [
            {"role": "system", "content": SCRIPT_SYSTEM},
            {"role": "user", "content": script_prompt(topic, points)},
        ],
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
        log("no AI script available: using the built-in Hindi template")
        plan = template_plan(topic, points)
    plan["title"] = plan.get("title") or f"{short(topic, 60)} | {CHANNEL}"
    plan["summary"] = plan.get("summary") or f"{short(topic, 80)} को आसान हिंदी में समझें।"
    plan["topic"], plan["format"], plan["script_source"] = topic, fmt, source
    for i, sc in enumerate(plan["scenes"]):
        sc["id"] = i
        fallback_prompt = sc.get("broll_prompt") or "cinematic abstract dark background with soft blue light"
        if not str(sc.get("image_prompt") or "").strip():
            sc["image_prompt"] = fallback_prompt
        if not str(sc.get("broll_prompt") or "").strip():
            sc["broll_prompt"] = sc["image_prompt"]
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
    run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", f"{seconds:.2f}", "-c:a", "libmp3lame", "-b:a", "128k", path,
    ])


# --------------------------------------------------------------------------
# 3. Visuals: Fonts, Editorial Diagrams & Pillow Cards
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
DEJAVU = {
    False: "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    True: "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
}


@lru_cache(maxsize=None)
def find_font(bold: bool) -> str:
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
            return cand
    raise RuntimeError("no usable font found (install fonts-noto-core)")


@lru_cache(maxsize=None)
def load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
    return ImageFont.truetype(find_font(bold), size, layout_engine=engine)


LATIN_CANDIDATES = {
    False: [
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSans-Regular.ttf",
    ],
    True: [
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSans-Bold.ttf",
    ],
}
DEVA_RE = re.compile(r"[\u0900-\u097F\u200c\u200d]")


@lru_cache(maxsize=None)
def find_latin_font(bold: bool) -> str:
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
                kind = cur or "l"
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


def make_background(path: Path, W: int, H: int, idx: int, topic: str = "",
                    scene: dict | None = None, total_scenes: int = 5) -> None:
    """Editorial diagram/infographic background when AI images or B-roll are unavailable."""
    bw, bh = int(W * 1.25) // 2 * 2, int(H * 1.25) // 2 * 2
    sw, sh = bw // 4, bh // 4
    grad = Image.linear_gradient("L").resize((sw, sh))
    palettes = [
        ((9, 13, 24), (20, 32, 58), (64, 136, 255)),
        ((12, 11, 24), (36, 21, 58), (156, 102, 255)),
        ((8, 20, 24), (16, 46, 56), (45, 212, 191)),
        ((22, 14, 12), (52, 28, 20), (251, 146, 60)),
    ]
    top, bottom, accent = palettes[idx % len(palettes)]
    base = Image.merge("RGB", [
        grad.point(lambda v, a=top[c], b=bottom[c]: int(a + (b - a) * v / 255)) for c in range(3)
    ])
    glow_mask = Image.new("L", (sw, sh), 0)
    cx = [0.22, 0.78, 0.50, 0.30][idx % 4]
    cy = [0.24, 0.30, 0.55, 0.34][idx % 4]
    r = int(min(sw, sh) * 0.45)
    ImageDraw.Draw(glow_mask).ellipse((cx * sw - r, cy * sh - r, cx * sw + r, cy * sh + r), fill=145)
    glow_mask = glow_mask.filter(ImageFilter.GaussianBlur(r * 0.55))
    base = Image.composite(Image.new("RGB", (sw, sh), accent), base, glow_mask)
    big = base.resize((bw, bh), Image.BICUBIC)
    draw = ImageDraw.Draw(big)

    # Subtle grid lines for technical/explainer feel
    step = 96
    grid_col = (accent[0] // 5, accent[1] // 5, accent[2] // 5)
    for x in range(0, bw, step):
        draw.line([(x, 0), (x, bh)], fill=grid_col, width=1)
    for y in range(0, bh, step):
        draw.line([(0, y), (bw, y)], fill=grid_col, width=1)

    # Decorative orbital rings in upper visual zone
    ring_cx, ring_cy = bw // 2, int(bh * (0.23 if H > W else 0.28))
    for rad, w in [(210, 3), (300, 2), (390, 1)]:
        draw.ellipse(
            (ring_cx - rad, ring_cy - rad, ring_cx + rad, ring_cy + rad),
            outline=(accent[0], accent[1], accent[2]),
            width=w,
        )

    # Step flow pills in visual zone
    pill_font = MixedFont(True, 34)
    labels = ["INPUT", "PROCESS", "OUTPUT"] if idx % 2 == 0 else ["CONCEPT", "LOGIC", "IMPACT"]
    total_w = sum(int(pill_font.getlength(lbl)) + 72 for lbl in labels) + 48 * 2
    px = (bw - total_w) // 2
    py = int(bh * (0.36 if H > W else 0.80))
    for j, lbl in enumerate(labels):
        lw = int(pill_font.getlength(lbl)) + 72
        active = (j == idx % len(labels))
        fill_c = (accent[0] // 2, accent[1] // 2, accent[2] // 2) if active else (18, 22, 34)
        draw.rounded_rectangle((px, py, px + lw, py + 64), 32, fill=fill_c, outline=accent, width=3)
        pill_font.draw(draw, px + 36, py + 12, lbl, (255, 255, 255))
        if j < len(labels) - 1:
            draw.line([(px + lw + 8, py + 32), (px + lw + 40, py + 32)], fill=accent, width=4)
        px += lw + 48

    # Top progress bar
    bar_w = int(bw * 0.82)
    bx = (bw - bar_w) // 2
    by = int(bh * 0.065)
    draw.rounded_rectangle((bx, by, bx + bar_w, by + 12), 6, fill=(35, 42, 60))
    prog = max(0.15, min(1.0, (idx + 1) / max(total_scenes, 1)))
    draw.rounded_rectangle((bx, by, bx + int(bar_w * prog), by + 12), 6, fill=accent)

    # Topic watermark pill
    if topic:
        t_font = MixedFont(True, 36)
        t_txt = short(topic.upper(), 38)
        tw = int(t_font.getlength(t_txt)) + 56
        tx = (bw - tw) // 2
        ty = by + 28
        draw.rounded_rectangle((tx, ty, tx + tw, ty + 58), 29, fill=(14, 18, 30), outline=accent, width=2)
        t_font.draw(draw, tx + 28, ty + 10, t_txt, (235, 242, 255))

    noise = Image.effect_noise((bw, bh), 8).convert("RGB")
    Image.blend(big, noise, 0.02).save(path)


def make_card(path: Path, scene: dict, W: int, H: int, vertical: bool, alpha: int,
              compact: bool = False) -> None:
    if compact:
        if vertical:
            rect = (60, int(H * 0.44), W - 60, int(H * 0.695))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 68, 44, 2, 44, 32, 2
        else:
            rect = (120, int(H * 0.46), W - 120, int(H * 0.80))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 62, 40, 1, 42, 32, 2
        gap, reserve, radius = 22, 84, 40
    else:
        if vertical:
            rect = (70, int(H * 0.43), W - 70, int(H * 0.74))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 76, 46, 2, 50, 34, 3
        else:
            rect = (150, int(H * 0.36), W - 150, int(H * 0.78))
            t_start, t_min, t_lines, b_start, b_min, b_lines = 72, 44, 2, 48, 34, 3
        gap, reserve, radius = 34, 96, 44

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(rect, radius, outline=(92, 140, 255, 235), width=8)
    layer = Image.alpha_composite(layer, glow.filter(ImageFilter.GaussianBlur(24)))

    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle(rect, radius, fill=(14, 16, 22, alpha))
    draw.rounded_rectangle(rect, radius, outline=(170, 196, 255, 160), width=2)

    max_w = (rect[2] - rect[0]) - 120
    t_font, t_lines_ = fit_text(scene["title"], True, t_start, t_min, max_w, t_lines)
    b_font, b_lines_ = fit_text(scene["on_screen_text"], False, b_start, b_min, max_w, b_lines)
    t_lh, b_lh = int(t_font.size * 1.45), int(b_font.size * 1.45)
    block_h = len(t_lines_) * t_lh + gap + 4 + gap + len(b_lines_) * b_lh
    area_top, area_bottom = rect[1], rect[3] - reserve
    y = area_top + max(18, (area_bottom - area_top - block_h) // 2)

    for line in t_lines_:
        x = (W - t_font.getlength(line)) / 2
        t_font.draw(draw, x, y, line, (255, 255, 255, 255))
        y += t_lh
    y += gap
    draw.rounded_rectangle(((W - 120) // 2, y, (W + 120) // 2, y + 4), 2, fill=(110, 155, 255, 255))
    y += 4 + gap
    for line in b_lines_:
        x = (W - b_font.getlength(line)) / 2
        b_font.draw(draw, x, y, line, (206, 214, 232, 255))
        y += b_lh

    w_font = MixedFont(False, 32 if compact else 34)
    wm_w = w_font.getlength(HANDLE)
    w_font.draw(draw, (W - wm_w) / 2, rect[3] - (62 if compact else 76), HANDLE,
                (150, 175, 235, 230))
    layer.save(path)


def make_background_from_image(img: Image.Image, path: Path, W: int, H: int) -> None:
    bw, bh = int(W * 1.25) // 2 * 2, int(H * 1.25) // 2 * 2
    fitted = ImageOps.fit(img.convert("RGB"), (bw, bh), Image.LANCZOS)
    fitted = ImageEnhance.Brightness(fitted).enhance(0.86)
    fitted = ImageEnhance.Color(fitted).enhance(1.10)
    shade = Image.linear_gradient("L").resize((bw, bh)).point(lambda v: int(v * 0.56))
    fitted.paste((0, 0, 0), (0, 0, bw, bh), shade)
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
    from gradio_client import Client

    space = cfg["space"]
    args = fill_placeholders(cfg.get("args", []), mapping)
    params = fill_placeholders(cfg.get("params", {}), mapping)
    timeout = cfg.get("timeout_seconds", 60)

    def attempt():
        try:
            client = Client(space, token=hf_token) if hf_token else Client(space)
        except TypeError:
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
# 3b-2. AI images (one per scene + diagnostic log)
# --------------------------------------------------------------------------
def _fetch_gemini_image(provider: dict, prompt: str, timeout: float, key: str):
    if not key:
        raise RuntimeError("missing GEMINI_API_KEY")
    model = provider.get("model", "gemini-2.5-flash-image")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    for part in data["candidates"][0]["content"]["parts"]:
        blob = part.get("inlineData") or part.get("inline_data")
        if blob and blob.get("data"):
            img = Image.open(io.BytesIO(base64.b64decode(blob["data"])))
            img.load()
            return img.convert("RGB")
    raise RuntimeError("Gemini returned no image")


def _fetch_image(provider: dict, prompt: str, w: int, h: int, seed: int,
                 timeout: float, hf_token: str, gemini_key: str = ""):
    kind = provider.get("type", "get")
    if kind == "gemini":
        return _fetch_gemini_image(provider, prompt, timeout, gemini_key)
    url = (
        provider["url"]
        .replace("{prompt}", urllib.parse.quote(prompt))
        .replace("{width}", str(w))
        .replace("{height}", str(h))
        .replace("{seed}", str(seed))
    )
    headers = {"User-Agent": "Mozilla/5.0 ExplainByAashuStudio"}
    data = None
    if kind == "hf_post":
        if not hf_token:
            raise RuntimeError("missing HF_TOKEN")
        headers.update({
            "Authorization": f"Bearer {hf_token}",
            "Content-Type": "application/json",
            "Accept": "image/png",
        })
        data = json.dumps({"inputs": prompt, "parameters": {"width": w, "height": h}}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    img = Image.open(io.BytesIO(raw))
    img.load()
    if min(img.size) < 256:
        raise RuntimeError(f"image too small: {img.size}")
    return img.convert("RGB")


def generate_image(prompt: str, seed: int, vertical: bool, cfg: dict, hf_token: str,
                   gemini_key: str = "", diag_log: list | None = None):
    w, h = cfg.get(
        "gen_size_vertical" if vertical else "gen_size_horizontal",
        [768, 1344] if vertical else [1344, 768],
    )
    full_prompt = f"{prompt}. {cfg.get('style_suffix', '')}".strip()
    timeout = cfg.get("timeout_seconds", 60)
    providers = [p for p in cfg.get("providers", []) if p.get("enabled", True)]
    for round_no in range(cfg.get("retries", 1) + 1):
        for provider in providers:
            pname = provider.get("name", "provider")
            try:
                img = run_with_timeout(
                    lambda pr=provider: _fetch_image(pr, full_prompt, w, h, seed, timeout, hf_token, gemini_key),
                    timeout + 15,
                )
                if img is not None:
                    log(f"AI image ok via {pname}")
                    if diag_log is not None:
                        diag_log.append(f"seed={seed} {pname}: OK")
                    return img
            except urllib.error.HTTPError as exc:
                msg = f"HTTP {exc.code} {exc.reason}"
                log(f"image via {pname} failed: {msg}")
                if diag_log is not None:
                    diag_log.append(f"seed={seed} round={round_no} {pname}: {msg}")
            except Exception as exc:  # noqa: BLE001
                msg = str(exc)[:180]
                log(f"image via {pname} failed: {msg}")
                if diag_log is not None:
                    diag_log.append(f"seed={seed} round={round_no} {pname}: {msg}")
        if round_no < cfg.get("retries", 1):
            time.sleep(cfg.get("retry_wait_seconds", 6))
    return None


# --------------------------------------------------------------------------
# 3c. Scene video
# --------------------------------------------------------------------------
def ff_scene(idx, dur, audio, bg_png, card_png, broll, W, H, out, mode):
    n = max(int(round(dur * FPS)), 2)
    fade_out_at = max(dur - FADE, 0)
    cmd = ["ffmpeg", "-y"]
    if broll:
        cmd += ["-stream_loop", "-1", "-t", f"{dur:.3f}", "-i", broll]
        bg_chain = (
            f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"boxblur=8:2,eq=brightness=-0.08:saturation=1.05,fps={FPS},setsar=1[bg]"
        )
    elif mode == "static":
        cmd += ["-loop", "1", "-t", f"{dur:.3f}", "-i", bg_png]
        bg_chain = f"[0:v]scale={W}:{H},fps={FPS},setsar=1[bg]"
    else:
        cmd += ["-i", bg_png]
        cy = "y='ih/2-(ih/zoom/2)'"
        motions = [
            f"z='min(zoom+0.0009,1.22)':x='iw/2-(iw/zoom/2)':{cy}",
            f"z='if(eq(on,1),1.22,max(zoom-0.0009,1.0))':x='iw/2-(iw/zoom/2)':{cy}",
            f"z=1.18:x='(iw-iw/zoom)*on/{n}':{cy}",
            f"z=1.18:x='(iw-iw/zoom)*(1-on/{n})':{cy}",
        ]
        bg_chain = f"[0:v]zoompan={motions[idx % 4]}:d={n}:s={W}x{H}:fps={FPS},setsar=1[bg]"
    cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", card_png, "-i", audio]
    graph = (
        f"{bg_chain};"
        f"[1:v]format=rgba,fade=t=in:st=0.12:d=0.4:alpha=1[cd];"
        f"[bg][cd]overlay=x=0:y='28*pow(max(0,1-t/0.55),2)':format=auto,"
        f"fade=t=in:st=0:d={FADE},fade=t=out:st={fade_out_at:.3f}:d={FADE},format=yuv420p[v];"
        f"[2:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={dur:.3f},"
        f"afade=t=in:st=0:d=0.04,afade=t=out:st={max(dur - 0.1, 0):.3f}:d=0.1[a]"
    )
    cmd += [
        "-filter_complex", graph, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
        "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", out,
    ]
    run(cmd)


def build_scene_video(idx, dur, audio, bg_png, card_png, broll, W, H, out):
    attempts = []
    if broll:
        attempts.append((broll, "normal"))
    attempts += [(None, "normal"), (None, "static")]
    for clip, mode in attempts:
        try:
            ff_scene(idx, dur, audio, bg_png, card_png, clip, W, H, out, mode)
            return
        except Exception as exc:  # noqa: BLE001
            log(f"scene {idx} render ({'b-roll' if clip else mode}) failed: {str(exc)[:300]}")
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


def make_cues(scenes, timings, max_words):
    cues = []
    for sc, (start, audio_dur) in zip(scenes, timings):
        narration = fix_hindi_typos(sc["narration"])
        sentences = [s.strip() for s in re.split(r"(?<=[।.?!])\s+", narration) if s.strip()]
        chunks = []
        for sentence in sentences:
            words = sentence.split()
            for k in range(0, len(words), max_words):
                chunks.append(" ".join(words[k:k + max_words]))
        total = sum(len(c) for c in chunks) or 1
        t, span = start + 0.08, max(audio_dur - 0.1, 0.5)
        for chunk in chunks:
            d = span * len(chunk) / total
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
    d = f"{seconds + 2:.2f}"
    expr = (
        "0.25*sin(2*PI*110*t)+0.16*sin(2*PI*220*t)+0.12*sin(2*PI*261.63*t)"
        "+0.10*sin(2*PI*329.63*t)"
    )
    run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={d}",
        "-af", (
            "lowpass=f=1200,tremolo=f=0.16:d=0.35,aecho=0.7:0.6:500|800:0.3|0.2,"
            "pan=stereo|c0=c0|c1=c0,afade=t=in:d=2,afade=t=out:st="
            f"{max(seconds - 1, 0):.2f}:d=3"
        ),
        path,
    ])


def try_hf_bgm(tools, seconds, work: Path, hf_token):
    cfg = tools.get("bgm_primary", {})
    if not cfg.get("enabled"):
        return None
    log("trying Hugging Face music ...")
    mapping = {
        "{prompt}": "calm ambient lo-fi background music, soft, no vocals",
        "{duration}": int(min(seconds, 30)),
    }
    found = call_space(cfg, mapping, (".wav", ".mp3", ".flac", ".ogg"), hf_token)
    if not found:
        return None
    dest = work / "bgm_hf.wav"
    run(["ffmpeg", "-y", "-i", found, "-ar", "48000", "-ac", "2", dest])
    return dest


def final_render(concat: Path, out_dir: Path, out_path: Path, W, H, vertical,
                 burn: bool, bgm, total: float) -> None:
    combos = []
    for combo in [(burn, bgm is not None), (burn, False), (False, bgm is not None), (False, False)]:
        if combo not in combos:
            combos.append(combo)

    px_size, px_margin_v, px_outline = (54, 280, 4) if vertical else (46, 70, 4)
    k = 288.0 / H
    style = (
        f"FontName=Noto Sans Devanagari,FontSize={px_size * k:.2f},Bold=1,"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H80000000,"
        f"BorderStyle=1,Outline={px_outline * k:.2f},Shadow={2 * k:.2f},Alignment=2,"
        f"MarginV={round(px_margin_v * k)},MarginL={round(60 * k)},MarginR={round(60 * k)}"
    )
    for use_burn, use_bgm in combos:
        cmd = ["ffmpeg", "-y", "-i", concat]
        if use_bgm:
            cmd += ["-stream_loop", "-1", "-i", bgm]
        vf = (
            f"[0:v]subtitles=captions.srt:original_size={W}x{H}:force_style='{style}'[v]"
            if use_burn else "[0:v]null[v]"
        )
        if use_bgm:
            af = (
                "[0:a]aresample=48000[a0];[1:a]aresample=48000,volume=-23dB[b];"
                "[a0][b]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[am];"
                "[am]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
            )
        else:
            af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
        cmd += [
            "-filter_complex", f"{vf};{af}", "-map", "[v]", "-map", "[a]",
            "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k",
            "-ar", "48000", "-movflags", "+faststart", out_path,
        ]
        try:
            run(cmd, cwd=out_dir)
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
        if word.isupper() or len(word) > 5:
            add(word)
    generic = [
        CHANNEL, "Hindi", "Explained", "Education", "Learn", "HindiExplainer",
        "Knowledge", "Shorts" if vertical else "YouTube", "Facts", "Trending",
    ]
    for g in generic:
        add(g)
    return {
        "title": short(plan.get("title") or topic, 95),
        "description": (
            f"{plan.get('summary') or topic}\n"
            f"ऐसे और वीडियो के लिए {HANDLE} को सब्सक्राइब करें।"
        ),
        "hashtags": tags[:10],
    }


def write_release_body(path: Path, seo: dict, topic: str) -> None:
    blob = json.dumps(seo, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e")
    blob = blob.replace("--", "-\\u002d")
    text = (
        f"**{seo['title']}**\n\n{seo['description']}\n\n{' '.join(seo['hashtags'])}\n\n"
        f"Topic: {topic}\n\n<!--SEO_JSON {blob} -->\n"
    )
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
    topic = clean_topic(args.topic)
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
        log("WARNING: Pillow has no libraqm; Hindi conjuncts may render incorrectly")

    plan = build_plan(topic, args.format, points, tools, hf_token, gemini_key)
    (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    scenes = plan["scenes"]

    tts_cfg = tools.get("tts_fallback", {})
    hf_cfg = tools.get("broll_primary", {})
    hf_on = bool(args.use_hf and hf_cfg.get("enabled"))
    hf_fail_streak, hf_limit = 0, hf_cfg.get("max_consecutive_failures", 2)
    gw, gh = hf_cfg.get(
        "gen_size_vertical" if vertical else "gen_size_horizontal",
        [512, 704] if vertical else [704, 512],
    )

    img_cfg = tools.get("image_gen", {})
    ai_on = bool(args.ai_images and img_cfg.get("enabled", True))
    img_fail_streak, img_limit = 0, img_cfg.get("max_consecutive_failures", 4)
    ai_count = 0
    diag_log: list[str] = []

    scene_files, timings, cursor = [], [], 0.0
    for i, sc in enumerate(scenes):
        log(f"scene {i + 1}/{len(scenes)}: {sc['title']}")
        audio = work / f"scene_{i:02d}.mp3"
        if not synth_voice(sc["narration"], audio, tts_cfg):
            est = max(3.0, len(sc["narration"]) / 13)
            log(f"voice failed, using {est:.1f}s of silence")
            make_silence(audio, est)
        audio_dur = probe_duration(audio)
        dur = round((audio_dur + SCENE_PAD) * FPS) / FPS

        broll = None
        if hf_on and hf_fail_streak < hf_limit:
            log("requesting B-roll from Hugging Face ...")
            mapping = {
                "{prompt}": sc["broll_prompt"],
                "{width}": gw,
                "{height}": gh,
                "{duration}": hf_cfg.get("duration_seconds", 2),
            }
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
                    log("Hugging Face B-roll keeps failing; using diagram/slides for the rest")

        ai_img = None
        if not broll and ai_on and img_fail_streak < img_limit:
            log("generating AI image for this scene ...")
            ai_img = generate_image(
                sc.get("image_prompt") or sc["broll_prompt"],
                13 + i * 7,
                vertical,
                img_cfg,
                hf_token,
                gemini_key,
                diag_log,
            )
            if ai_img is not None:
                img_fail_streak = 0
                ai_count += 1
            else:
                img_fail_streak += 1
                if img_fail_streak >= img_limit:
                    log("AI images keep failing; using editorial diagram fallback")

        bg_png, card_png = work / f"bg_{i:02d}.png", work / f"card_{i:02d}.png"
        if ai_img is not None:
            make_background_from_image(ai_img, bg_png, W, H)
        else:
            make_background(bg_png, W, H, i, topic=topic, scene=sc, total_scenes=len(scenes))
        has_visual = bool(broll or ai_img is not None)
        make_card(
            card_png, sc, W, H, vertical,
            alpha=175 if has_visual else 198,
            compact=has_visual,
        )

        scene_mp4 = work / f"scene_{i:02d}.mp4"
        build_scene_video(i, dur, audio, bg_png, card_png, broll, W, H, scene_mp4)
        scene_files.append(scene_mp4)
        timings.append((cursor, audio_dur))
        cursor += dur
    total = cursor
    log(f"visuals: {ai_count} AI images, {len(scenes) - ai_count} other scenes")
    if diag_log:
        (out_dir / "image_debug.log").write_text("\n".join(diag_log) + "\n", encoding="utf-8")

    cues = make_cues(scenes, timings, max_words=6 if vertical else 9)
    write_srt(out_dir / "captions.srt", cues)

    list_file = work / "concat.txt"
    list_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in scene_files), encoding="utf-8")
    concat = work / "concat.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", concat])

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

    seo = build_seo(plan, vertical)
    (out_dir / "seo.json").write_text(json.dumps(seo, ensure_ascii=False, indent=2), encoding="utf-8")
    write_release_body(out_dir / "release_body.md", seo, topic)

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
    os._exit(code)
