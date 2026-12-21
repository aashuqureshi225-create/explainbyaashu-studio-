#!/usr/bin/env python3
"""
ExplainByAashu Studio - Zero-Key Dynamic Video Orchestrator.

No Pexels/Pixabay key needed:
  1. Script & storyboard (Gemini -> Hindi smart template)
  2. Natural Hindi voiceover (edge-tts)
  3. Multi-cut visuals per scene:
       a) Wikimedia Commons real photos/diagrams (100% free, no API key)
       b) Optional Gemini image (if GEMINI_API_KEY is set)
       c) Rich procedural motion-graphic cards + animated lower-thirds
  4. Clean Hindi captions (captions.srt)
  5. Final FFmpeg render + SEO metadata (seo.json & release_body.md)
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
SCENE_PAD = 0.28
FADE = 0.18

HINDI_TYPO_FIXES = {
    "प्यूफिल": "प्यूपिल",
    "कसी": "किसी",
    "वजियान": "विज्ञान",
    "इलेक्ट्रूर्किल": "इलेक्ट्रिकल",
    "ट्रांजिस्टरर": "ट्रांजिस्टर",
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


def run(cmd, cwd=None, check=True):
    cmd = [str(c) for c in cmd]
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f"cmd failed ({proc.returncode}): {proc.stderr[-1500:]}")
    return proc


def probe_duration(path: Path) -> float:
    proc = run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", path,
    ])
    return float(proc.stdout.strip())


def load_tools() -> dict:
    path = ROOT / "tools.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# --------------------------------------------------------------------------
# 1. Script & Storyboard
# --------------------------------------------------------------------------
POINT_TEMPLATES = [
    ("{t} क्या है?", "बुनियादी परिभाषा",
     "{t} को आसान शब्दों में समझते हैं। यह आधुनिक साइंस और रोज़मर्रा की तकनीक का एक बहुत ही ज़रूरी हिस्सा है।"),
    ("यह कैसे काम करता है?", "अंदर की प्रक्रिया",
     "यह छोटे इनपुट सिग्नल या बदलाव को पकड़कर उसे बड़े और उपयोगी आउटपुट में बदल देता है। इसकी रफ़्तार और सटीकता कमाल की होती है।"),
    ("असली ज़िंदगी में उपयोग", "कहाँ काम आता है",
     "मोबाइल फ़ोन, कंप्यूटर, मेडिकल मशीनों और स्मार्ट डिवाइसेज़ में इसका रोज़ इस्तेमाल होता है। इसके बिना आज की दुनिया अधूरी है।"),
    ("खास बातें और सावधानी", "ज़्यादातर लोग नहीं जानते",
     "{t} के बारे में सबसे खास बात इसकी क्षमता और कंट्रोल है। सही जानकारी होने पर इसे समझना और इस्तेमाल करना बेहद आसान हो जाता है।"),
    ("मुख्य निष्कर्ष", "आज हमने क्या सीखा",
     "अब आप {t} का पूरा सिद्धांत आसान भाषा में समझ चुके हैं। ऐसे ही ज्ञानवर्धक वीडियो के लिए चैनल को सब्सक्राइब ज़रूर करें।"),
]
POINT_PICKS = {3: [0, 1, 2], 4: [0, 1, 2, 3], 5: [0, 1, 2, 3, 4]}


def template_plan(topic: str, points: int) -> dict:
    scenes = [{
        "kind": "intro",
        "title": "स्वागत है",
        "on_screen_text": short(topic, 55),
        "narration": f"नमस्ते दोस्तों, {CHANNEL} में आपका स्वागत है। आज के वीडियो में हम {topic} को बिल्कुल आसान भाषा में समझेंगे।",
        "search_query": topic,
        "image_prompt": f"{topic} diagram technology science",
    }]
    for idx in POINT_PICKS[points]:
        t, sub, narr = POINT_TEMPLATES[idx]
        scenes.append({
            "kind": "point",
            "title": short(t.format(t=topic), 48),
            "on_screen_text": short(sub.format(t=topic), 55),
            "narration": narr.format(t=topic),
            "search_query": topic,
            "image_prompt": f"{topic} working principle diagram",
        })
    scenes.append({
        "kind": "outro",
        "title": "धन्यवाद",
        "on_screen_text": f"Subscribe {HANDLE}",
        "narration": f"अगर यह जानकारी पसंद आई हो, तो वीडियो को लाइक करें और {CHANNEL} को सब्सक्राइब करें।",
        "search_query": topic,
        "image_prompt": f"{topic} technology",
    })
    return {
        "title": f"{short(topic, 55)} आसान हिंदी में | {CHANNEL}",
        "summary": f"{short(topic, 80)} को आसान हिंदी में समझें।",
        "hashtags": [f"#{CHANNEL}", "#HindiExplainer", "#Science", "#Knowledge"],
        "scenes": scenes,
    }


SCRIPT_SYSTEM = (
    "You are a Hindi YouTube explainer scriptwriter. Write crisp, natural spoken Hindi in Devanagari. "
    "Also provide a short 2-3 word English 'search_query' for each scene to find real Wikimedia Commons images/diagrams. "
    "Reply ONLY with valid JSON."
)


def parse_plan(content: str, points: int, fallback_topic: str):
    m = re.search(r"\{.*\}", content or "", re.S)
    if not m:
        return None
    data = json.loads(m.group(0))
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != points + 2:
        return None
    clean = []
    for i, sc in enumerate(scenes):
        narr = fix_hindi_typos(sc.get("narration", ""))
        if not narr:
            return None
        sq = str(sc.get("search_query") or sc.get("image_prompt") or fallback_topic).strip()
        clean.append({
            "kind": "intro" if i == 0 else ("outro" if i == len(scenes) - 1 else "point"),
            "title": short(fix_hindi_typos(sc.get("title") or f"बिंदु {i}"), 48),
            "on_screen_text": short(fix_hindi_typos(sc.get("on_screen_text") or ""), 58),
            "narration": narr,
            "search_query": short(sq, 60),
            "image_prompt": short(str(sc.get("image_prompt") or sq), 220),
        })
    clean[-1]["on_screen_text"] = f"Subscribe {HANDLE}"
    return {
        "title": short(fix_hindi_typos(data.get("title") or ""), 90),
        "summary": short(fix_hindi_typos(data.get("summary") or ""), 150),
        "hashtags": [str(x) for x in (data.get("hashtags") or []) if isinstance(x, str)],
        "scenes": clean,
    }


def gemini_plan(topic: str, points: int, cfg: dict, key: str):
    prompt = (
        f"Topic: {topic}. Channel: {CHANNEL}. Create {points + 2} scenes (1 intro, {points} main points, 1 outro). "
        "Each narration: 2 short Hindi sentences (~25-35 words). No emojis. "
        'JSON format: {"title":"","summary":"","hashtags":[],"scenes":[{"title":"","on_screen_text":"","narration":"","search_query":"2-3 English keywords","image_prompt":"English visual prompt"}]}'
    )
    body = {
        "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"},
    }
    models = cfg.get("models") or ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = json.load(resp)
            txt = "".join(p.get("text", "") for p in raw["candidates"][0]["content"]["parts"])
            plan = parse_plan(txt, points, topic)
            if plan:
                log(f"Gemini script ok ({model})")
                return plan
        except Exception as exc:  # noqa: BLE001
            log(f"Gemini {model} skipped: {str(exc)[:140]}")
    return None


def build_plan(topic: str, fmt: str, points: int, tools: dict, gemini_key: str) -> dict:
    plan, src = None, "template"
    g_cfg = tools.get("gemini", {})
    if gemini_key and g_cfg.get("enabled", True):
        plan = gemini_plan(topic, points, g_cfg, gemini_key)
        if plan:
            src = "gemini"
    if plan is None:
        plan = template_plan(topic, points)
    plan["topic"], plan["format"], plan["script_source"] = topic, fmt, src
    for i, sc in enumerate(plan["scenes"]):
        sc["id"] = i
    return plan


# --------------------------------------------------------------------------
# 2. Voiceover
# --------------------------------------------------------------------------
async def _edge_save(text: str, voice: str, rate: str, path: Path) -> None:
    import edge_tts
    await asyncio.wait_for(edge_tts.Communicate(text, voice, rate=rate).save(str(path)), 60)


def synth_voice(text: str, path: Path, cfg: dict) -> bool:
    voices = [cfg.get("voice", "hi-IN-MadhurNeural"), cfg.get("backup_voice", "hi-IN-SwaraNeural")]
    rate = cfg.get("rate", "+5%")
    for v in voices:
        for _ in range(3):
            try:
                asyncio.run(_edge_save(text, v, rate, path))
                if path.exists() and path.stat().st_size > 1000:
                    return True
            except Exception:  # noqa: BLE001
                time.sleep(1.0)
    return False


# --------------------------------------------------------------------------
# 3. Free No-Key Media (Wikimedia Commons) + Optional Gemini Image
# --------------------------------------------------------------------------
def fetch_wikimedia_images(query: str, limit: int = 8) -> list[str]:
    """Fetch free high-res image/diagram URLs from Wikimedia Commons (NO API KEY NEEDED)."""
    q = urllib.parse.quote(query)
    url = (
        "https://commons.wikimedia.org/w/api.php"
        f"?action=query&generator=search&gsrsearch=filetype:bitmap+{q}"
        f"&gsrnamespace=6&gsrlimit={limit}&prop=imageinfo&iiprop=url|size&iiurlwidth=1280&format=json"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "ExplainByAashuStudio/1.0 (https://youtube.com/@explainbyaashu)"},
    )
    urls = []
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        pages = (data.get("query") or {}).get("pages") or {}
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            w = info.get("thumbwidth") or info.get("width") or 0
            h = info.get("thumbheight") or info.get("height") or 0
            img_url = info.get("thumburl") or info.get("url")
            if img_url and w >= 500 and h >= 350 and not img_url.lower().endswith(".svg"):
                urls.append(img_url)
    except Exception as exc:  # noqa: BLE001
        log(f"Wikimedia search note: {str(exc)[:100]}")
    return urls


def download_image(url: str, dest: Path) -> bool:
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "ExplainByAashuStudio/1.0 (https://youtube.com/@explainbyaashu)"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
        img = Image.open(io.BytesIO(raw))
        img.load()
        if min(img.size) < 300:
            return False
        img.convert("RGB").save(dest, format="JPEG", quality=92)
        return True
    except Exception:  # noqa: BLE001
        return False


def fetch_gemini_image(prompt: str, key: str, dest: Path) -> bool:
    if not key:
        return False
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-image:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseModalities": ["IMAGE"]}}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.load(resp)
        for part in data["candidates"][0]["content"]["parts"]:
            blob = part.get("inlineData") or part.get("inline_data")
            if blob and blob.get("data"):
                img = Image.open(io.BytesIO(base64.b64decode(blob["data"])))
                img.load()
                img.convert("RGB").save(dest, format="JPEG", quality=92)
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


# --------------------------------------------------------------------------
# 4. Typography & Motion Graphics Plates
# --------------------------------------------------------------------------
@lru_cache(maxsize=None)
def get_font(bold: bool, size: int):
    cands = (
        ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for p in cands:
        if os.path.exists(p):
            engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
            return ImageFont.truetype(p, size, layout_engine=engine)
    return ImageFont.load_default()


def make_framed_photo_slide(photo_path: Path, out_path: Path, W: int, H: int, vertical: bool,
                            idx: int, total: int, topic: str) -> None:
    """Creates a blurred-backdrop + crisp framed subject visual (looks great for both 9:16 and 16:9)."""
    src = Image.open(photo_path).convert("RGB")
    bg = ImageOps.fit(src, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.42)
    draw = ImageDraw.Draw(bg)

    # Top progress bar
    margin = 56
    bar_y = 84 if vertical else 48
    draw.rounded_rectangle((margin, bar_y, W - margin, bar_y + 12), 6, fill=(255, 255, 255, 60))
    pct = max(0.12, min(1.0, (idx + 1) / max(total, 1)))
    draw.rounded_rectangle((margin, bar_y, margin + int((W - 2 * margin) * pct), bar_y + 12), 6, fill=(56, 189, 248))

    # Crisp subject window in upper-center
    if vertical:
        box = (64, 175, W - 64, int(H * 0.51))
    else:
        box = (180, 100, W - 180, int(H * 0.61))
    bw, bh = box[2] - box[0], box[3] - box[1]
    fg = ImageOps.contain(src, (bw - 16, bh - 16), Image.LANCZOS)
    draw.rounded_rectangle(box, 32, fill=(12, 16, 28), outline=(56, 189, 248), width=4)
    px = box[0] + (bw - fg.width) // 2
    py = box[1] + (bh - fg.height) // 2
    bg.paste(fg, (px, py))

    # Topic badge
    f_badge = get_font(True, 30)
    badge = f"  {short(topic.upper(), 28)}  "
    draw.rounded_rectangle((margin, bar_y + 26, margin + 460, bar_y + 76), 22, fill=(15, 23, 42), outline=(56, 189, 248), width=2)
    draw.text((margin + 20, bar_y + 34), badge, font=f_badge, fill=(240, 249, 255))

    bg.save(out_path, format="PNG")


def make_infographic_slide(out_path: Path, W: int, H: int, vertical: bool,
                         idx: int, total: int, topic: str) -> None:
    """High-contrast procedural infographic background if no photo is available."""
    palettes = [
        ((10, 15, 30), (56, 189, 248), (129, 140, 248)),
        ((16, 12, 28), (192, 132, 252), (56, 189, 248)),
        ((8, 24, 28), (45, 212, 191), (250, 204, 21)),
        ((26, 14, 14), (251, 146, 60), (244, 114, 182)),
    ]
    bg_c, p1, p2 = palettes[idx % len(palettes)]
    img = Image.new("RGB", (W, H), bg_c)
    draw = ImageDraw.Draw(img)

    for x in range(0, W, 88):
        draw.line([(x, 0), (x, H)], fill=(26, 35, 56), width=1)
    for y in range(0, H, 88):
        draw.line([(0, y), (W, y)], fill=(26, 35, 56), width=1)

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx = int(W * (0.3 if idx % 2 == 0 else 0.7))
    cy = int(H * (0.30 if vertical else 0.40))
    gd.ellipse((cx - 320, cy - 320, cx + 320, cy + 320), fill=(*p1, 95))
    gd.ellipse((W - cx - 240, cy + 90, W - cx + 240, cy + 570), fill=(*p2, 65))
    img = Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(85))).convert("RGB")
    draw = ImageDraw.Draw(img)

    margin = 56
    bar_y = 84 if vertical else 48
    draw.rounded_rectangle((margin, bar_y, W - margin, bar_y + 12), 6, fill=(40, 48, 70))
    pct = max(0.12, min(1.0, (idx + 1) / max(total, 1)))
    draw.rounded_rectangle((margin, bar_y, margin + int((W - 2 * margin) * pct), bar_y + 12), 6, fill=p1)

    # Diagram nodes
    box = (64, 175, W - 64, int(H * 0.51)) if vertical else (180, 100, W - 180, int(H * 0.61))
    draw.rounded_rectangle(box, 32, fill=(14, 20, 36), outline=p1, width=3)
    steps = ["01 • CONCEPT", "02 • WORKING", "03 • IMPACT"]
    f_step = get_font(True, 34)
    ny = box[1] + 55
    step_gap = (box[3] - box[1] - 110) // 3
    for s_i, label in enumerate(steps):
        active = (s_i == idx % 3)
        rx0, rx1 = box[0] + 44, box[2] - 44
        ry0, ry1 = ny + s_i * step_gap, ny + s_i * step_gap + 76
        draw.rounded_rectangle(
            (rx0, ry0, rx1, ry1), 22,
            fill=(p1[0] // 3, p1[1] // 3, p1[2] // 3) if active else (22, 30, 50),
            outline=p1 if active else (60, 74, 105),
            width=3 if active else 1,
        )
        draw.text((rx0 + 32, ry0 + 18), label, font=f_step, fill=(255, 255, 255))

    f_badge = get_font(True, 30)
    draw.rounded_rectangle((margin, bar_y + 26, margin + 460, bar_y + 76), 22, fill=(15, 23, 42), outline=p1, width=2)
    draw.text((margin + 20, bar_y + 34), f"  {short(topic.upper(), 28)}  ", font=f_badge, fill=(240, 249, 255))
    img.save(out_path, format="PNG")


def make_lower_third(path: Path, W: int, H: int, vertical: bool, sc: dict) -> None:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    if vertical:
        rect = (52, int(H * 0.54), W - 52, int(H * 0.73))
    else:
        rect = (110, int(H * 0.64), W - 110, int(H * 0.85))
    draw.rounded_rectangle(rect, 32, fill=(10, 14, 24, 218), outline=(56, 189, 248, 210), width=3)
    f_title = get_font(True, 54 if vertical else 46)
    f_sub = get_font(False, 38 if vertical else 32)
    draw.text((rect[0] + 36, rect[1] + 24), short(sc["title"], 32), font=f_title, fill=(255, 255, 255))
    draw.rounded_rectangle((rect[0] + 36, rect[1] + 96, rect[0] + 190, rect[1] + 104), 4, fill=(56, 189, 248))
    draw.text((rect[0] + 36, rect[1] + 122), short(sc["on_screen_text"], 44), font=f_sub, fill=(210, 230, 255))
    layer.save(path)


def animate_slide(slide_png: Path, dur: float, W: int, H: int, out_mp4: Path, motion_idx: int) -> None:
    n = max(int(round(dur * FPS)), 2)
    motions = [
        "z='min(zoom+0.0010,1.16)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
        "z='if(eq(on,1),1.16,max(zoom-0.0010,1.0))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
        f"z=1.12:x='(iw-iw/zoom)*on/{n}':y='ih/2-(ih/zoom/2)'",
        f"z=1.12:x='(iw-iw/zoom)*(1-on/{n})':y='ih/2-(ih/zoom/2)'",
    ]
    run([
        "ffmpeg", "-y", "-i", slide_png,
        "-vf", f"zoompan={motions[motion_idx % 4]}:d={n}:s={W}x{H}:fps={FPS},setsar=1",
        "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", out_mp4,
    ])


def split_sentences(text: str) -> list[str]:
    parts = [s.strip() for s in re.split(r"(?<=[।.?!])\s+", text.strip()) if s.strip()]
    return parts or [text.strip()]


# --------------------------------------------------------------------------
# 5. Captions & SEO
# --------------------------------------------------------------------------
def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(path: Path, scenes, timings, max_words=5):
    lines, idx = [], 1
    for sc, (start, dur) in zip(scenes, timings):
        words = fix_hindi_typos(sc["narration"]).split()
        chunks = [" ".join(words[k:k + max_words]) for k in range(0, len(words), max_words)] or [sc["narration"]]
        step = max(0.4, dur / len(chunks))
        for j, ch in enumerate(chunks):
            a = start + j * step
            b = min(start + dur, a + step - 0.04)
            lines += [str(idx), f"{srt_time(a)} --> {srt_time(max(a + 0.2, b))}", ch, ""]
            idx += 1
    path.write_text("\n".join(lines), encoding="utf-8")


def build_seo(plan: dict, vertical: bool) -> dict:
    topic = plan["topic"]
    tags = []

    def add(tag: str):
        tag = re.sub(r"[^\w\u0900-\u097F]", "", tag.lstrip("#"))
        if tag and f"#{tag}".lower() not in [t.lower() for t in tags]:
            tags.append(f"#{tag}")

    for t in plan.get("hashtags", []):
        add(t)
    for w in re.split(r"\s+", topic):
        if len(w) > 3:
            add(w)
    for g in [CHANNEL, "Hindi", "Explained", "Education", "Shorts" if vertical else "YouTube", "Science", "Facts"]:
        add(g)
    return {
        "title": short(plan.get("title") or topic, 95),
        "description": f"{plan.get('summary') or topic}\nऐसे और वीडियो के लिए {HANDLE} को सब्सक्राइब करें।",
        "hashtags": tags[:10],
    }


def write_release_body(path: Path, seo: dict, topic: str) -> None:
    blob = json.dumps(seo, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("--", "-\\u002d")
    text = (
        f"**{seo['title']}**\n\n{seo['description']}\n\n{' '.join(seo['hashtags'])}\n\n"
        f"Topic: {topic}\n\n<!--SEO_JSON {blob} -->\n"
    )
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main() -> int:
    p = argparse.ArgumentParser(description="ExplainByAashu Zero-Key Video Studio")
    p.add_argument("--topic", required=True)
    p.add_argument("--format", default="9:16", choices=["9:16", "16:9"])
    p.add_argument("--points", type=int, default=3)
    p.add_argument("--use-hf", type=str2bool, nargs="?", const=True, default=False)
    p.add_argument("--ai-images", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--burn-captions", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--add-bgm", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--output-dir", default="dist")
    args = p.parse_args()

    topic = clean_topic(args.topic)
    if not topic:
        log("empty topic")
        return 2
    vertical = args.format == "9:16"
    W, H = (1080, 1920) if vertical else (1920, 1080)
    tools = load_tools()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    out_dir = Path(args.output_dir).resolve()
    work = out_dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    plan = build_plan(topic, args.format, min(5, max(3, args.points)), tools, gemini_key)
    (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # Pre-fetch Wikimedia free images for the topic (no API key needed)
    wiki_urls = fetch_wikimedia_images(topic, limit=10)
    wiki_files: list[Path] = []
    for idx_u, u in enumerate(wiki_urls):
        dst = work / f"wiki_{idx_u}.jpg"
        if download_image(u, dst):
            wiki_files.append(dst)
    log(f"Wikimedia free images fetched: {len(wiki_files)}")

    scenes = plan["scenes"]
    scene_mp4s, timings, cursor, photo_cursor = [], [], 0.0, 0

    for i, sc in enumerate(scenes):
        log(f"rendering scene {i + 1}/{len(scenes)}: {sc['title']}")
        audio = work / f"voice_{i:02d}.mp3"
        if not synth_voice(sc["narration"], audio, tools.get("tts_fallback", {})):
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4", audio])
        adur = probe_duration(audio)
        dur = round((adur + SCENE_PAD) * FPS) / FPS

        sentences
