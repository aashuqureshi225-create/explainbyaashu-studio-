#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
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
SCENE_PAD = 0.45
FADE = 0.25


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


def run(cmd, cwd=None, check=True):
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
            "title": short(sc["title"], 60),
            "on_screen_text": short(sc["on_screen_text"], 70),
            "narration": " ".join(sc["narration"].split()),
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
    body = {
        "systemInstruction": {"parts": [{"text": SCRIPT_SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": script_prompt(topic, points)}]}],
        "generationConfig": {"temperature": 0.8, "maxOutputTokens": 8192,
                             "responseMimeType": "application/json"},
    }
    models = cfg.get("models") or ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"]
    for model in models:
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
            "(check GEMINI_API_KEY / models in tools.json)")
        plan = template_plan(topic, points)
    plan["title"] = plan.get("title") or f"{short(topic, 60)} | {CHANNEL}"
    plan["summary"] = plan.get("summary") or f"{short(topic, 80)} को आसान हिंदी में समझें।"
    plan["topic"], plan["format"], plan["script_source"] = topic, fmt, source
    for i, sc in enumerate(plan["scenes"]):
        sc["id"] = i
        sc.setdefault("image_prompt", sc.
