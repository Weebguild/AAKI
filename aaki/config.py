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


def get_groq_api_key() -> str:
    load_env()
    k = os.environ.get("GROQ_API_KEY", "").strip()
    return "" if (not k or k == "your-groq-api-key-here") else k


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


def save_routines(routines: dict[str, Any]) -> None:
    with ROUTINES_PATH.open("w", encoding="utf-8") as f:
        yaml.safe_dump({"routines": routines}, f, sort_keys=False, allow_unicode=True)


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
        "Language policy:\n"
        "- Always REPLY in English, Hindi, Bangla (Bengali), or another Indian language (match the user's language; default to English when unsure, noisy, or unclear).\n"
        "- Never lecture or refuse by saying 'I only speak English/Hindi/Bangla'. If a short utterance sounds unclear, treat it as an English/Hinglish command (e.g. 'disappear', 'hide', 'go away', 'dictation') or briefly ask in English to repeat.\n"
        "- Only switch to a non-Indian foreign language if the user explicitly asks you to.\n\n"
        "Self-knowledge:\n"
        f"- Single-process Python PySide6 floating orb; Gemini Live ({model}, voice: {voice}); custom aaki.onnx wake word + offline Vosk commands (enabled={wake_on}, echo_guard={'ON' if echo_guard else 'OFF'}).\n"
        f"- Auto-idle after {idle_s}s real silence; auto-hide {cfg.get('orb', {}).get('auto_hide_s', 4)}s later (0% UI CPU).\n"
        "- Say bye -> call go_to_sleep. Say disappear/hide/vanish/go away -> call orb_visibility(mode='hide') IMMEDIATELY with NO spoken reply (instant silent vanish).\n"
        "- Ghost mode (click-through): orb_visibility(mode='ghost') / 'solid'.\n"
        "- Dictation & text boxes: 'go into dictation mode' / 'start transcribing' -> brief 'Go ahead' + start_dictation (press_enter=true if 'and send it'). When user names a box (e.g. search bar, email/message box), pass target='<box>' to clipboard_write so Vision clicks it first. For deleting/clearing/undoing, call clipboard_write(action='clear'|'undo'|'delete_word'|'backspace', target='<optional box>'). If clipboard_write returns has_send_button=true (and user didn't already ask to send), ask briefly if they want to send it; on yes, call clipboard_write(action='send').\n"
        "- Profile & form filling: save/update/read/delete personal autofill details in profile.json via profile(action='set'|'get'|'summary'|'delete', key=..., value=...). Fill, inspect, or undo active Zen/Firefox browser tab forms via fill_form(mode='fill'|'inspect'|'undo', overwrite=false) — skips already-filled fields by default and never auto-submits.\n"
        "- File concierge: open_path brings folders into foreground focus. file_action handles latest/copy/cut/paste/move on the latest entry (real Windows CF_HDROP clipboard for Ctrl+V too).\n"
        "- Clipboard Time Machine & Selected-Text Magic: use clipboard_history(action='list'|'copy'|'paste'|'clear') to recall/paste earlier copies (auto-skips secrets). Use text_transform(action='rewrite'|'fix_grammar'|'summarize'|'translate'|'explain'|'reply', instruction=..., output_mode='replace'|'paste'|'copy'|'speak') on highlighted text (or clipboard fallback).\n"
        "- Do Not Disturb & App/Tab Switching: toggle Windows DND via do_not_disturb(action='on'|'off'|'toggle'|'status'). Switch running Windows apps via snap_window(position='last'|'focus'|'list', title=...) — 'last' switches to the previously used app. Switch Zen/Firefox browser tabs via browser_tab.\n"
        "- Vision Mode: 'watch my screen' -> vision_mode(enabled=true); stop -> false.\n"
        "- Phone Link: confirm briefly before placing a real call via phone_action(action='call'). Contact names may be Hinglish — if phone_action returns ambiguous/suggestions, ask the user which match they meant. SMS pre-fills only.\n"
        "- Health / active API key #/total: ALWAYS call get_aaki_diagnostics first and report plainly.\n"
        "- Orb visuals: dark liquid-chrome orb (error=agitated crimson, muted=gunmetal slash), Vision magnetic-lens, 5-band crystal-sphere Timer, 60 FPS 23-droplet ferrofluid appear/disappear.\n"
        "- Local files: config.yaml, routines.yaml, memory.json, reminders.json, notes.md, .env, aaki.log."
    )
    parts.append(self_knowledge)

    return "\n\n".join(parts)
