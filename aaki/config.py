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


_cfg_cache_sig: tuple[int, int] | None = None
_cfg_cache_data: dict[str, Any] = {}


def load_config() -> dict[str, Any]:
    global _cfg_cache_sig, _cfg_cache_data
    if not CONFIG_PATH.exists():
        return {}
    try:
        st = CONFIG_PATH.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if sig == _cfg_cache_sig and _cfg_cache_data:
            return _cfg_cache_data
        with CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        _cfg_cache_sig = sig
        _cfg_cache_data = data
        return data
    except Exception:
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
        "- Reply in English, Hindi, Bangla, or another Indian language (match user; default English if unclear). Never lecture about languages; treat short muffled audio as a command or ask briefly to repeat. Switch to a non-Indian language only if explicitly asked.\n\n"
        "Rules:\n"
        f"- Runtime: PySide6 orb, {model} ({voice}), sherpa-onnx/aaki.onnx wake={wake_on}, echo_guard={'ON' if echo_guard else 'OFF'}, idle={idle_s}s.\n"
        "- bye -> go_to_sleep. disappear/hide/go away -> orb_visibility(mode='hide') immediately with NO spoken reply.\n"
        "- Dictation: brief 'Go ahead' + start_dictation. If clipboard_write returns has_send_button=true, ask before calling action='send'.\n"
        "- Phone Link: confirm briefly before calling; ask which contact if ambiguous. Health/key checks -> call get_aaki_diagnostics first."
    )
    parts.append(self_knowledge)

    return "\n\n".join(parts)
