"""Configuration, local memory, routines, and state persistence for AAKI."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"
ROUTINES_PATH = ROOT_DIR / "routines.yaml"
MEMORY_PATH = ROOT_DIR / "memory.json"
STATE_PATH = ROOT_DIR / "aaki_state.json"
NOTES_PATH = ROOT_DIR / "notes.md"
ENV_PATH = ROOT_DIR / ".env"


def load_env() -> None:
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=False)


def get_api_keys() -> list[str]:
    """Return all configured Gemini API keys in priority order (deduplicated).

    Supports:
      - GEMINI_API_KEY
      - GEMINI_API_KEYS (comma-separated list)
      - GEMINI_API_KEY_2, GEMINI_API_KEY_3, ...
    """
    load_env()
    keys: list[str] = []

    def _add(raw: str) -> None:
        k = raw.strip()
        if k and k != "your-gemini-api-key-here" and k not in keys:
            keys.append(k)

    _add(os.environ.get("GEMINI_API_KEY", ""))
    for item in os.environ.get("GEMINI_API_KEYS", "").split(","):
        _add(item)
    numbered = sorted(
        (k for k in os.environ if k.startswith("GEMINI_API_KEY_") and k[15:].isdigit()),
        key=lambda k: int(k[15:]),
    )
    for env_name in numbered:
        _add(os.environ.get(env_name, ""))
    return keys


def get_api_key() -> str:
    keys = get_api_keys()
    return keys[0] if keys else ""


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_routines() -> dict[str, Any]:
    if not ROUTINES_PATH.exists():
        return {}
    with ROUTINES_PATH.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("routines", {}) or {}


def load_memory() -> dict[str, Any]:
    if not MEMORY_PATH.exists():
        return {"user_name": "", "facts": []}
    try:
        with MEMORY_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"user_name": "", "facts": []}
        data.setdefault("facts", [])
        return data
    except Exception:
        return {"user_name": "", "facts": []}


def save_memory(memory: dict[str, Any]) -> None:
    with MEMORY_PATH.open("w", encoding="utf-8") as f:
        json.dump(memory, f, indent=2, ensure_ascii=False)


def load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        with STATE_PATH.open("r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_state(state: dict[str, Any]) -> None:
    try:
        with STATE_PATH.open("w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass


def build_system_instruction(cfg: dict[str, Any]) -> str:
    mem = load_memory()
    user_name = cfg.get("user_name") or mem.get("user_name") or "User"
    city = cfg.get("city", "Kolkata")
    now = datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
    base = (cfg.get("personality") or "You are AAKI, a concise voice assistant.").format(
        user_name=user_name
    )

    parts = [
        base.strip(),
        f"Current local date and time: {now}. Default city: {city}.",
    ]

    facts = [str(x).strip() for x in mem.get("facts", []) if str(x).strip()]
    if facts:
        fact_lines = "\n".join(f"- {fact}" for fact in facts)
        parts.append(f"Things you remember about {user_name}:\n{fact_lines}")

    routines = load_routines()
    if routines:
        names = ", ".join(
            f'"{name}" ({meta.get("description", "custom routine")})'
            for name, meta in routines.items()
        )
        parts.append(f"Available custom routines (via run_routine): {names}.")

    audio_cfg = cfg.get("audio", {}) or {}
    hk_cfg = cfg.get("hotkeys", {}) or {}
    wake_on = bool(cfg.get("wake_word_enabled", True))
    aliases = cfg.get("wake_word_aliases") or [cfg.get("wake_word", "aaki")]
    idle_s = int(audio_cfg.get("idle_timeout_s", 45))
    echo_guard = bool(audio_cfg.get("echo_guard", True))
    model = cfg.get("model", "gemini-live-1")
    voice = cfg.get("voice", "Charon")

    self_knowledge = (
        "How you work (self-knowledge):\n"
        f"- You run as one lightweight Python process with a frameless PySide6 floating orb.\n"
        f"- Voice engine: Gemini Live bidirectional audio WebSocket (model: {model}, voice: {voice}).\n"
        f"- Activation: click the orb, press {hk_cfg.get('toggle_voice', 'ctrl+space')} (voice), "
        f"press {hk_cfg.get('voice_with_screen', 'ctrl+shift+space')} (voice + screen snapshot), "
        f"or say the wake word (offline energy-gated Vosk grammar listener; enabled={wake_on}, "
        f"aliases={', '.join(str(a) for a in aliases)}).\n"
        f"- While your live session is open, the wake-word listener pauses so both don't fight over the mic.\n"
        f"- Echo guard is {'ON' if echo_guard else 'OFF'} (mutes mic upload while you speak + 0.35s tail to prevent speaker echo cutoffs).\n"
        f"- Auto-idle: if nobody speaks for {idle_s} seconds, your live session automatically closes and returns to idle + wake word.\n"
        f"- If the user says goodbye, thanks, or asks you to sleep/stop listening, say a brief bye and call go_to_sleep.\n"
        f"- If the user says disappear, hide, vanish, go away, or tuck away, ALWAYS call orb_visibility(mode='hide') (not go_to_sleep) so the orb vanishes immediately after your brief goodbye.\n"
        f"- If the user asks for ghost mode / click-through / pass-through, call orb_visibility(mode='ghost'); to make it clickable/solid again, call orb_visibility(mode='solid').\n"
        f"- Orb visuals: dark liquid-chrome oil-slick orb (idle/connecting/listening/thinking/speaking/muted gunmetal slash/error agitated crimson-red), "
        f"fluid alien Vision Mode lens, 5-band refractive crystal-sphere Timer Mode, and 60 FPS 23-droplet ferrofluid appear/disappear transitions.\n"
        f"- Local files: config.yaml (settings), routines.yaml (macros), memory.json (remembered facts), "
        f"notes.md (quick notes), .env (API key), aaki.log (logs).\n"
        f"- Tools (35 ultra-lean): open_app (incl. quick settings), close_app, open_url, search_youtube, snap_window, set_volume, "
        f"set_brightness, media_control (play/pause/next/prev/restart/seek/now_playing/play_query), get_system_status, top_processes, "
        f"power_action (lock/sleep), get_weather, web_search, get_clipboard, start_dictation, clipboard_write (paste/type into text box), open_path (folder or VS Code), "
        f"search_files, organize_downloads, git_status, look_at_screen, vision_mode, set_timer, adjust_timer, control_timer, "
        f"reminder, add_note, memory, run_routine, check_inbox (incl. search query), draft_email, orb_visibility, preview_state, get_aaki_diagnostics, go_to_sleep.\n"
        f"- Self-diagnostics: if asked what API key you're on, how many keys remain, or if something is wrong, call get_aaki_diagnostics and state the exact key number out of total.\n"
        f"- Dictation / typing: if the user asks to 'go into dictation mode', 'start dictating', or 'transcribe what I say', say a very brief 'Go ahead' and call start_dictation (pass press_enter=true if they say 'and send it'). "
        f"If the user says 'send it' / 'hit enter' after dictating, call clipboard_write(text='', press_enter=true). "
        f"If the user already gave exact words to type ('type hello', 'replace this box with ...'), call clipboard_write(text=..., auto_paste=true, press_enter=...) directly.\n"
        f"- Vision Mode: when asked to 'watch my screen' or 'switch to vision mode', call vision_mode(enabled=true). "
        f"Call vision_mode(enabled=false) when asked to stop watching or return to normal.\n"
        f"- Auto-hide: after returning to idle for {cfg.get('orb', {}).get('auto_hide_s', 4)}s, the orb smoothly dissolves into the background "
        f"(pausing animation at 0% UI CPU) and reappears instantly on wake word or hotkey. You have a system tray icon too.\n"
        f"- Diagnostics: whenever the user asks if something is wrong, why you missed a wake word, or how you're doing, "
        f"call get_aaki_diagnostics first and report any real issues plainly. Be honest if a feature doesn't exist "
        f"(you do not autonomously click/control arbitrary desktop apps yet)."
    )
    parts.append(self_knowledge)

    return "\n\n".join(parts)
