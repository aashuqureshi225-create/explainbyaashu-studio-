#!/usr/bin/env python3
"""
ExplainByAashu Studio - Dynamic Video Orchestrator (Best Balance Edition).

Pipeline:
  1. Script/plan (Gemini -> HF LLM -> Hindi template)
  2. Per-sentence edge-tts voiceover + exact ffprobe timing
  3. Multi-cut visuals per scene (Pexels HD video/photo -> AI image -> Motion graphics)
  4. Timed SRT captions (with typo cleanup)
  5. Final FFmpeg render (BGM at -23 dB, loudnorm, H.264/AAC MP4)
  6. SEO JSON + release_body.md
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


def run_with_timeout(fn, timeout: float):
    box = {}

    def target():
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise TimeoutError(f"timed out after {timeout}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def load_tools() -> dict:
    path = ROOT / "tools.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


# --------------------------------------------------------------------------
# 1. Plan & Script
# --------------------------------------------------------------------------
POINT_TEMPLATES = [
    ("{t} क्या है?", "बुनियादी परिभाषा",
     "{t} को आसान शब्दों में समझते हैं। यह रोज़मर्रा की तकनीक और सिस्टम का अहम हिस्सा है।"),
    ("यह कैसे काम करता है?", "मुख्य सिद्धांत",
     "अंदर से यह इनपुट को कंट्रोल करके आउटपुट बदलता है। छोटे सिग्नल से बड़ा असर पैदा करना इसकी ताकत है।"),
    ("असली उदाहरण", "कहाँ इस्तेमाल होता है",
     "स्मार्टफोन, प्रोसेसर और पावर सर्किट में इसका रोज़ इस्तेमाल होता है। तेज़ स्विचिंग से डिवाइस ठंडे और तेज़ रहते हैं।"),
    ("आम गलतियां", "इनसे बचें",
     "गलत रेटिंग या ओवरहीटिंग सबसे बड़ी समस्या है। हमेशा डेटाशीट और लिमिट चेक करके आगे बढ़ें।"),
    ("निष्कर्ष", "आज का takeaway",
     "अब आप {t} का core concept समझ चुके हैं। ऐसे ही आसान explainers के लिए सब्सक्राइब करें।"),
]
POINT_PICKS = {3: [0, 1, 2], 4: [0, 1, 2, 3], 5: [0, 1, 2, 3, 4]}


def short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def template_plan(topic: str, points: int) -> dict:
    scenes = [{
        "kind": "intro",
        "title": "स्वागत है",
        "on_screen_text": short(topic, 55),
        "narration": f"नमस्ते दोस्तों, {CHANNEL} में आपका स्वागत है। आज 60 सेकंड में {topic} समझते हैं।",
        "image_prompt": f"futuristic macro view of {topic}, glowing rim light, dark studio, no text",
    }]
    for idx in POINT_PICKS[points]:
        t, sub, narr = POINT_TEMPLATES[idx]
        scenes.append({
            "kind": "point",
            "title": short(t.format(t=topic), 48),
            "on_screen_text": short(sub.format(t=topic), 55),
            "narration": narr.format(t=topic),
            "image_prompt": f"clean 3d technical diagram of {topic}, {sub}, neon blue cyan lighting, no text",
        })
    scenes.append({
        "kind": "outro",
        "title": "धन्यवाद",
        "on_screen_text": f"Subscribe {HANDLE}",
        "narration": f"वीडियो अच्छा लगा हो तो {CHANNEL} को सब्सक्राइब करें। मिलते हैं अगले वीडियो में।",
        "image_prompt": "minimal dark motion graphic subscribe button glow, no text",
    })
    return {
        "title": f"{short(topic, 55)} | {CHANNEL}",
        "summary": f"{short(topic, 80)} आसान हिंदी में।",
        "hashtags": [f"#{CHANNEL}", "#HindiExplainer", "#Shorts"],
        "scenes": scenes,
    }


SCRIPT_SYSTEM = (
    "You are a fast-paced Hindi YouTube Shorts/explainer scriptwriter. "
    "Use short punchy Devanagari sentences. Reply ONLY with valid JSON."
)


def parse_plan(content: str, points: int):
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
        img = sc.get("image_prompt") or sc.get("broll_prompt") or "dark tech abstract neon lighting, no text"
        clean.append({
            "kind": "intro" if i == 0 else ("outro" if i == len(scenes) - 1 else "point"),
            "title": short(fix_hindi_typos(sc.get("title") or f"Point {i}"), 48),
            "on_screen_text": short(fix_hindi_typos(sc.get("on_screen_text") or ""), 58),
            "narration": narr,
            "image_prompt": short(img, 240),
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
        f"Topic: {topic}. Channel: {CHANNEL}. Create {points + 2} scenes (1 intro, {points} points, 1 outro). "
        "Keep each narration crisp (2 short sentences, ~22-30 words). No emojis. "
        'JSON: {"title":"","summary":"","hashtags":[],"scenes":[{"title":"","on_screen_text":"","narration":"","image_prompt":""}]}'
    )
    body = {
        "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"},
    }
    models = cfg.get("models") or ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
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
            plan = parse_plan(txt, points)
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
    rate = cfg.get("rate", "+6%")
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
# 3. Visuals: Pexels B-Roll -> Gemini Image -> Animated Motion Graphic
# --------------------------------------------------------------------------
def fetch_pexels_media(query: str, vertical: bool, api_key: str, out_dir: Path, idx: int):
    if not api_key:
        return None, None
    q = urllib.parse.quote(query[:60])
    # Try vertical/landscape HD video first
    orientation = "portrait" if vertical else "landscape"
    url = f"https://api.pexels.com/videos/search?query={q}&per_page=3&orientation={orientation}"
    req = urllib.request.Request(url, headers={"Authorization": api_key, "User-Agent": "ExplainByAashu"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        for vid in data.get("videos", []):
            files = sorted(vid.get("video_files", []), key=lambda f: f.get("width", 0), reverse=True)
            for vf in files:
                if vf.get("link") and vf.get("width", 0) >= 640:
                    dest = out_dir / f"pexels_{idx}.mp4"
                    urllib.request.urlretrieve(vf["link"], dest)
                    if dest.exists() and dest.stat().st_size > 50000:
                        return "video", dest
    except Exception:  # noqa: BLE001
        pass

    # Fallback to photo
    purl = f"https://api.pexels.com/v1/search?query={q}&per_page=3&orientation={orientation}"
    req = urllib.request.Request(purl, headers={"Authorization": api_key, "User-Agent": "ExplainByAashu"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
        for ph in data.get("photos", []):
            src = (ph.get("src") or {}).get("large2x") or (ph.get("src") or {}).get("large")
            if src:
                dest = out_dir / f"pexels_{idx}.jpg"
                urllib.request.urlretrieve(src, dest)
                if dest.exists() and dest.stat().st_size > 10000:
                    return "image", dest
    except Exception:  # noqa: BLE001
        pass
    return None, None


def fetch_gemini_image(prompt: str, key: str, model: str = "gemini-2.5-flash-image"):
    if not key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseModalities": ["IMAGE"]}}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.load(resp)
        for part in data["candidates"][0]["content"]["parts"]:
            blob = part.get("inlineData") or part.get("inline_data")
            if blob and blob.get("data"):
                img = Image.open(io.BytesIO(base64.b64decode(blob["data"])))
                img.load()
                return img.convert("RGB")
    except Exception:  # noqa: BLE001
        return None
    return None


@lru_cache(maxsize=None)
def get_font(bold: bool, size: int):
    cands = (
        ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for p in cands:
        if os.path.exists(p):
            engine = ImageFont.Layout.RAQM if features.check("raqm") else ImageFont.Layout.BASIC
            return ImageFont.truetype(p, size, layout_engine=engine)
    return ImageFont.load_default()


def make_motion_graphic_bg(path: Path, W: int, H: int, idx: int, total: int, topic: str, sc: dict) -> None:
    """High-contrast explainer infographic plate (never an empty dark box)."""
    palettes = [
        ((10, 14, 28), (56, 189, 248), (129, 140, 248)),
        ((14, 12, 26), (192, 132, 252), (56, 189, 248)),
        ((8, 22, 26), (45, 212, 191), (250, 204, 21)),
        ((24, 14, 14), (251, 146, 60), (244, 114, 182)),
    ]
    bg_c, p1, p2 = palettes[idx % len(palettes)]
    img = Image.new("RGB", (W, H), bg_c)
    draw = ImageDraw.Draw(img)

    # Grid
    for x in range(0, W, 90):
        draw.line([(x, 0), (x, H)], fill=(28, 36, 56), width=1)
    for y in range(0, H, 90):
        draw.line([(0, y), (W, y)], fill=(28, 36, 56), width=1)

    # Glowing orbs
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx = int(W * (0.28 if idx % 2 == 0 else 0.72))
    cy = int(H * (0.28 if H > W else 0.42))
    gd.ellipse((cx - 340, cy - 340, cx + 340, cy + 340), fill=(*p1, 90))
    gd.ellipse((W - cx - 260, cy + 120, W - cx + 260, cy + 640), fill=(*p2, 65))
    img = Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(90))).convert("RGB")
    draw = ImageDraw.Draw(img)

    # Top progress bar + scene counter
    bar_margin = 64
    bar_y = 92 if H > W else 54
    draw.rounded_rectangle((bar_margin, bar_y, W - bar_margin, bar_y + 14), 7, fill=(38, 46, 68))
    pct = max(0.12, min(1.0, (idx + 1) / max(total, 1)))
    draw.rounded_rectangle((bar_margin, bar_y, bar_margin + int((W - 2 * bar_margin) * pct), bar_y + 14), 7, fill=p1)

    f_badge = get_font(True, 34)
    badge = f"SCENE {idx + 1}/{total}  •  {short(topic.upper(), 28)}"
    draw.rounded_rectangle((bar_margin, bar_y + 34, W - bar_margin, bar_y + 98), 24, fill=(18, 24, 40), outline=p1, width=2)
    draw.text((bar_margin + 28, bar_y + 46), badge, font=f_badge, fill=(240, 248, 255))

    # Visual bar chart / diagram block in center-top
    chart_top = int(H * (0.23 if H > W else 0.25))
    chart_h = int(H * (0.24 if H > W else 0.36))
    vals = [0.35, 0.65, 0.90, 0.55, 0.80]
    bw = (W - 2 * bar_margin - 40) // len(vals)
    for k, v in enumerate(vals):
        x0 = bar_margin + k * (bw + 10)
        bh = int(chart_h * v)
        y0 = chart_top + chart_h - bh
        col = p1 if k == (idx % len(vals)) else (42, 54, 82)
        draw.rounded_rectangle((x0, y0, x0 + bw, chart_top + chart_h), 18, fill=col)

    img.save(path)


def make_lower_third(path: Path, W: int, H: int, vertical: bool, sc: dict) -> None:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    if vertical:
        rect = (52, int(H * 0.54), W - 52, int(H * 0.74))
    else:
        rect = (90, int(H * 0.64), W - 90, int(H * 0.86))
    draw.rounded_rectangle(rect, 36, fill=(10, 14, 24, 210), outline=(120, 180, 255, 190), width=3)
    f_title = get_font(True, 58 if vertical else 50)
    f_sub = get_font(False, 40 if vertical else 34)
    draw.text((rect[0] + 38, rect[1] + 28), short(sc["title"], 34), font=f_title, fill=(255, 255, 255))
    draw.rounded_rectangle((rect[0] + 38, rect[1] + 106, rect[0] + 200, rect[1] + 114), 4, fill=(56, 189, 248))
    draw.text((rect[0] + 38, rect[1] + 132), short(sc["on_screen_text"], 46), font=f_sub, fill=(205, 224, 255))
    layer.save(path)


def render_clip_from_media(kind: str, media_path: Path, dur: float, W: int, H: int, out: Path, idx: int):
    if kind == "video":
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1"
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-t", f"{dur:.3f}", "-i", media_path,
             "-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", out])
    else:
        fitted = ImageOps.fit(Image.open(media_path).convert("RGB"), (int(W * 1.2), int(H * 1.2)), Image.LANCZOS)
        tmp_img = out.with_suffix(".png")
        fitted.save(tmp_img)
        n = max(int(round(dur * FPS)), 2)
        motion = "z='min(zoom+0.0012,1.22)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'" if idx % 2 == 0 else (
            "z='if(eq(on,1),1.22,max(zoom-0.0012,1.0))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        )
        run(["ffmpeg", "-y", "-i", tmp_img, "-vf", f"zoompan={motion}:d={n}:s={W}x{H}:fps={FPS},setsar=1",
             "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", out])


def split_sentences(text: str) -> list[str]:
    parts = [s.strip() for s in re.split(r"(?<=[।.?!])\s+", text.strip()) if s.strip()]
    return parts or [text.strip()]


def build_scene_with_cuts(idx, sc, audio_path, dur, W, H, vertical, total_scenes,
                          pexels_key, gemini_key, work: Path, out_mp4: Path):
    sentences = split_sentences(sc["narration"])
    cut_dur = max(2.2, dur / len(sentences))
    cut_clips = []

    for c_i, sent in enumerate(sentences):
        d = cut_dur if c_i < len(sentences) - 1 else max(1.0, dur - cut_dur * c_i)
        raw_clip = work / f"cut_{idx}_{c_i}.mp4"
        kind, media = fetch_pexels_media(f"{sc['image_prompt']} {sent[:24]}", vertical, pexels_key, work, idx * 10 + c_i)
        if media is None:
            g_img = fetch_gemini_image(sc["image_prompt"], gemini_key)
            if g_img is not None:
                p = work / f"gem_{idx}_{c_i}.png"
                g_img.save(p)
                kind, media = "image", p
        if media is not None:
            render_clip_from_media(kind, media, d, W, H, raw_clip, idx + c_i)
        else:
            bg_p = work / f"mg_{idx}_{c_i}.png"
            make_motion_graphic_bg(bg_p, W, H, idx + c_i, total_scenes, sc.get("title", ""), sc)
            render_clip_from_media("image", bg_p, d, W, H, raw_clip, idx + c_i)
        cut_clips.append(raw_clip)

    list_txt = work / f"cuts_{idx}.txt"
    list_txt.write_text("".join(f"file '{p.as_posix()}'\n" for p in cut_clips), encoding="utf-8")
    merged_v = work / f"merged_{idx}.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_txt, "-c", "copy", merged_v])

    card_png = work / f"card_{idx}.png"
    make_lower_third(card_png, W, H, vertical, sc)

    run([
        "ffmpeg", "-y", "-i", merged_v, "-loop", "1", "-t", f"{dur:.3f}", "-i", card_png, "-i", audio_path,
        "-filter_complex",
        f"[0:v][1:v]overlay=0:0:format=auto,fade=t=in:st=0:d={FADE},fade=t=out:st={max(dur-FADE,0):.3f}:d={FADE},format=yuv420p[v];"
        f"[2:a]aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={dur:.3f}[a]",
        "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "192k", out_mp4,
    ])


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


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--topic", required=True)
    p.add_argument("--format", default="9:16", choices=["9:16", "16:9"])
    p.add_argument("--points", type=int, default=3)
    p.add_argument("--burn-captions", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--add-bgm", type=str2bool, nargs="?", const=True, default=True)
    p.add_argument("--output-dir", default="dist")
    args = p.parse_args()

    topic = clean_topic(args.topic)
    vertical = args.format == "9:16"
    W, H = (1080, 1920) if vertical else (1920, 1080)
    tools = load_tools()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    pexels_key = os.environ.get("PEXELS_API_KEY", "").strip()

    out_dir = Path(args.output_dir).resolve()
    work = out_dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    plan = build_plan(topic, args.format, min(5, max(3, args.points)), tools, gemini_key)
    (out_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    scenes = plan["scenes"]
    scene_mp4s, timings, cursor = [], [], 0.0
    for i, sc in enumerate(scenes):
        audio = work / f"voice_{i:02d}.mp3"
        if not synth_voice(sc["narration"], audio, tools.get("tts_fallback", {})):
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "4", audio])
        adur = probe_duration(audio)
        dur = round((adur + SCENE_PAD) * FPS) / FPS
        mp4 = work / f"scene_{i:02d}.mp4"
        build_scene_with_cuts(i, sc, audio, dur, W, H, vertical, len(scenes), pexels_key, gemini_key, work, mp4)
        scene_mp4s.append(mp4)
        timings.append((cursor, adur))
        cursor += dur

    concat_txt = work / "scenes.txt"
    concat_txt.write_text("".join(f"file '{p.as_posix()}'\n" for p in scene_mp4s), encoding="utf-8")
    concat_mp4 = work / "concat.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", concat_mp4])

    srt_path = out_dir / "captions.srt"
    write_srt(srt_path, scenes, timings, max_words=5 if vertical else 8)

    final_mp4 = out_dir / "output.mp4"
    cmd = ["ffmpeg", "-y", "-i", concat_mp4]
    filters = []
    if args.burn_captions:
        style = "FontName=Noto Sans Devanagari,FontSize=18,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Alignment=2,MarginV=72"
        filters.append(f"[0:v]subtitles=captions.srt:original_size={W}x{H}:force_style='{style}'[v]")
        vmap = "[v]"
    else:
        vmap = "0:v"

    if args.add_bgm:
        bgm = work / "bgm.wav"
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"aevalsrc='0.2*sin(2*PI*110*t)+0.12*sin(2*PI*220*t)':s=48000:d={cursor+1:.2f}",
             "-af", "lowpass=f=900,pan=stereo|c0=c0|c1=c0", bgm])
        cmd += ["-i", bgm]
        filters.append("[0:a]aresample=48000[a0];[1:a]aresample=48000,volume=-23dB[b];[a0][b]amix=inputs=2:duration=first[am];[am]loudnorm=I=-14:TP=-1.5:LRA=11[a]")
        amap = "[a]"
    else:
        filters.append("[0:a]loudnorm=I=-14:TP=-1.5:LRA=11[a]")
        amap = "[a]"

    if filters:
        cmd += ["-filter_complex", ";".join(filters)]
    cmd += ["-map", vmap, "-map", amap, "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", final_mp4]
    run(cmd, cwd=out_dir)

    shutil.rmtree(work, ignore_errors=True)
    log(f"done: {final_mp4} ({probe_duration(final_mp4):.1f}s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        log(f"FATAL: {exc}")
        sys.exit(1)
