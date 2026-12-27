"""Fast local Windows tools, routines, memory actions, timers, and screen capture for AAKI."""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from typing import Any, Callable

import httpx
import mss
import psutil
import pyperclip
from PIL import Image

from aaki.config import (
    NOTES_PATH,
    ROOT_DIR,
    get_api_key,
    load_config,
    load_memory,
    load_routines,
    save_memory,
)

# Common Windows app aliases -> launch target
_APP_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "edge": "msedge",
    "firefox": "firefox",
    "brave": "brave",
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "explorer": "explorer",
    "files": "explorer",
    "terminal": "wt",
    "powershell": "powershell",
    "cmd": "cmd",
    "vscode": "code",
    "code": "code",
    "settings": "ms-settings:",
    "spotify": "spotify:",
    "discord": "discord:",
    "telegram": "tg:",
    "task manager": "taskmgr",
    "paint": "mspaint",
}

# Win32 virtual key codes for media/volume
_VK_MEDIA_PLAY_PAUSE = 0xB3
_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_KEYEVENTF_KEYUP = 0x0002


def _tap_vk(vk: int, times: int = 1) -> None:
    user32 = ctypes.windll.user32
    for _ in range(max(1, times)):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
        if times > 1:
            time.sleep(0.015)


def capture_screen_jpeg(max_width: int = 1280, quality: int = 75) -> bytes:
    """Capture the primary monitor and return compact JPEG bytes."""
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        raw = sct.grab(monitor)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def get_active_window_title() -> str:
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


class TimerManager:
    """Tracks a single active visual countdown timer for the orb's radial ring."""

    def __init__(self, on_done: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._label = ""
        self._start = 0.0
        self._end = 0.0
        self._timer: threading.Timer | None = None
        self._on_done = on_done

    def start(self, seconds: int, label: str = "Timer") -> None:
        seconds = max(1, int(seconds))
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._label = label
            self._start = time.monotonic()
            self._end = self._start + seconds
            t = threading.Timer(seconds, self._finish, args=(label,))
            t.daemon = True
            self._timer = t
            t.start()

    def _finish(self, label: str) -> None:
        with self._lock:
            self._timer = None
            self._end = 0.0
            self._start = 0.0
        if self._on_done:
            self._on_done(label)

    def progress(self) -> float | None:
        """Return remaining fraction (0.0..1.0) or None if no timer is running."""
        with self._lock:
            if not self._end:
                return None
            total = self._end - self._start
            rem = self._end - time.monotonic()
            if rem <= 0 or total <= 0:
                return None
            return max(0.0, min(1.0, rem / total))


class ToolExecutor:
    """Executes AAKI's local tools and exposes Gemini Live function declarations."""

    def __init__(
        self,
        timers: TimerManager,
        on_screen_request: Callable[[], None] | None = None,
        on_sleep_request: Callable[[], None] | None = None,
    ) -> None:
        self.timers = timers
        self.on_screen_request = on_screen_request
        self.on_sleep_request = on_sleep_request

    def declarations(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "open_app",
                "description": "Open a Windows application by name (e.g. Chrome, Notepad, VS Code, Calculator, Explorer, Spotify, Settings).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"app_name": {"type": "STRING"}},
                    "required": ["app_name"],
                },
            },
            {
                "name": "open_url",
                "description": "Open a website URL in the default browser.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"url": {"type": "STRING"}},
                    "required": ["url"],
                },
            },
            {
                "name": "set_volume",
                "description": "Adjust Windows system volume: set mute/unmute, or nudge up/down, or approximate a target level 0-100.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {
                            "type": "STRING",
                            "description": "One of: up, down, mute, level",
                        },
                        "level": {
                            "type": "INTEGER",
                            "description": "Optional target level 0-100 when action is level.",
                        },
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "media_control",
                "description": "Control media playback: play, pause, next, or previous.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {
                            "type": "STRING",
                            "description": "One of: play, pause, next, previous",
                        }
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "lock_pc",
                "description": "Lock the Windows workstation. Only call after the user confirms.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "get_system_status",
                "description": "Get CPU, RAM, battery status, and currently active window title.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "get_weather",
                "description": "Get current weather for a city (defaults to the user's configured city).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"city": {"type": "STRING"}},
                },
            },
            {
                "name": "get_clipboard",
                "description": "Read the current text in the Windows clipboard.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "set_clipboard",
                "description": "Copy text to the Windows clipboard.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"text": {"type": "STRING"}},
                    "required": ["text"],
                },
            },
            {
                "name": "set_timer",
                "description": "Start a countdown timer (shows a radial ring around the orb).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "seconds": {"type": "INTEGER"},
                        "label": {"type": "STRING"},
                    },
                    "required": ["seconds"],
                },
            },
            {
                "name": "add_note",
                "description": "Append a quick note with timestamp to the local notes.md file.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"text": {"type": "STRING"}},
                    "required": ["text"],
                },
            },
            {
                "name": "remember",
                "description": "Save a persistent personal fact or preference into local memory.json.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"fact": {"type": "STRING"}},
                    "required": ["fact"],
                },
            },
            {
                "name": "forget",
                "description": "Remove matching facts from local memory.json.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING"}},
                    "required": ["query"],
                },
            },
            {
                "name": "run_routine",
                "description": "Run a custom voice routine defined in routines.yaml (e.g. 'focus mode', 'wind down', 'morning brief').",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
            {
                "name": "look_at_screen",
                "description": "Capture the user's current screen and send it to the live session so you can see and describe what's on it.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "get_aaki_diagnostics",
                "description": "Inspect AAKI's own health: config, API key presence (never its value), wake-word model status, memory/routine counts, and recent warnings/errors from aaki.log.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "go_to_sleep",
                "description": "End the active live voice session and return AAKI to idle mode (listening for the wake word or hotkey again). Call when the user says goodbye, stop listening, or go to sleep.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
        ]

    def execute(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = args or {}
        try:
            handler = getattr(self, f"_tool_{name}", None)
            if not handler:
                return {"ok": False, "error": f"Unknown tool: {name}"}
            return handler(**args)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _tool_open_app(self, app_name: str) -> dict[str, Any]:
        key = app_name.strip().lower()
        target = _APP_ALIASES.get(key, app_name.strip())
        if target.endswith(":"):
            os.startfile(target)
        else:
            subprocess.Popen(
                ["cmd", "/c", "start", "", target],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        return {"ok": True, "opened": app_name}

    def _tool_open_url(self, url: str) -> dict[str, Any]:
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        webbrowser.open(url)
        return {"ok": True, "url": url}

    def _tool_set_volume(self, action: str = "level", level: int | None = None) -> dict[str, Any]:
        act = action.strip().lower()
        if act == "mute":
            _tap_vk(_VK_VOLUME_MUTE, 1)
            return {"ok": True, "action": "mute toggled"}
        if act == "up":
            _tap_vk(_VK_VOLUME_UP, 5)
            return {"ok": True, "action": "volume increased"}
        if act == "down":
            _tap_vk(_VK_VOLUME_DOWN, 5)
            return {"ok": True, "action": "volume decreased"}
        if level is not None:
            lvl = max(0, min(100, int(level)))
            # Simple, dependency-free approximation: reset to 0 then step up in increments of 2
            _tap_vk(_VK_VOLUME_DOWN, 50)
            _tap_vk(_VK_VOLUME_UP, round(lvl / 2))
            return {"ok": True, "target_level": lvl}
        return {"ok": False, "error": "Provide action or level"}

    def _tool_media_control(self, action: str) -> dict[str, Any]:
        act = action.strip().lower()
        if act in ("play", "pause", "toggle", "play/pause"):
            _tap_vk(_VK_MEDIA_PLAY_PAUSE, 1)
        elif act in ("next", "skip"):
            _tap_vk(_VK_MEDIA_NEXT, 1)
        elif act in ("previous", "prev", "back"):
            _tap_vk(_VK_MEDIA_PREV, 1)
        else:
            return {"ok": False, "error": f"Unknown media action: {action}"}
        return {"ok": True, "action": act}

    def _tool_lock_pc(self) -> dict[str, Any]:
        ctypes.windll.user32.LockWorkStation()
        return {"ok": True, "locked": True}

    def _tool_get_system_status(self) -> dict[str, Any]:
        cpu = psutil.cpu_percent(interval=0.1)
        mem = psutil.virtual_memory()
        batt = psutil.sensors_battery()
        result: dict[str, Any] = {
            "ok": True,
            "cpu_percent": cpu,
            "ram_percent": mem.percent,
            "ram_used_gb": round(mem.used / (1024**3), 1),
            "ram_total_gb": round(mem.total / (1024**3), 1),
            "active_window": get_active_window_title(),
        }
        if batt:
            result["battery_percent"] = round(batt.percent)
            result["charging"] = bool(batt.power_plugged)
        return result

    def _tool_get_weather(self, city: str | None = None) -> dict[str, Any]:
        target = (city or load_config().get("city") or "Kolkata").strip()
        with httpx.Client(timeout=6.0) as client:
            geo = client.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": target, "count": 1, "language": "en", "format": "json"},
            ).json()
            results = geo.get("results") or []
            if not results:
                return {"ok": False, "error": f"City not found: {target}"}
            lat = results[0]["latitude"]
            lon = results[0]["longitude"]
            resolved = results[0].get("name", target)
            w = client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": "temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code",
                    "timezone": "auto",
                },
            ).json()
        cur = w.get("current", {})
        return {
            "ok": True,
            "city": resolved,
            "temperature_c": cur.get("temperature_2m"),
            "feels_like_c": cur.get("apparent_temperature"),
            "humidity_percent": cur.get("relative_humidity_2m"),
            "wind_kmh": cur.get("wind_speed_10m"),
            "weather_code": cur.get("weather_code"),
        }

    def _tool_get_clipboard(self) -> dict[str, Any]:
        text = pyperclip.paste()
        return {"ok": True, "text": text[:4000]}

    def _tool_set_clipboard(self, text: str) -> dict[str, Any]:
        pyperclip.copy(text)
        return {"ok": True, "chars": len(text)}

    def _tool_set_timer(self, seconds: int, label: str = "Timer") -> dict[str, Any]:
        self.timers.start(seconds, label)
        return {"ok": True, "seconds": seconds, "label": label}

    def _tool_add_note(self, text: str) -> dict[str, Any]:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        with NOTES_PATH.open("a", encoding="utf-8") as f:
            f.write(f"- [{stamp}] {text.strip()}\n")
        return {"ok": True, "saved": True}

    def _tool_remember(self, fact: str) -> dict[str, Any]:
        mem = load_memory()
        cleaned = fact.strip()
        if cleaned and cleaned not in mem["facts"]:
            mem["facts"].append(cleaned)
            save_memory(mem)
        return {"ok": True, "remembered": cleaned}

    def _tool_forget(self, query: str) -> dict[str, Any]:
        mem = load_memory()
        q = query.strip().lower()
        before = len(mem["facts"])
        mem["facts"] = [f for f in mem["facts"] if q not in str(f).lower()]
        removed = before - len(mem["facts"])
        save_memory(mem)
        return {"ok": True, "removed": removed}

    def _tool_run_routine(self, name: str) -> dict[str, Any]:
        routines = load_routines()
        key = name.strip().lower()
        routine = routines.get(key)
        if not routine:
            for rname, rdata in routines.items():
                if key in rname.lower():
                    routine = rdata
                    key = rname
                    break
        if not routine:
            return {"ok": False, "error": f"Routine not found: {name}"}
        results = []
        for step in routine.get("actions", []):
            stype = step.get("type")
            sargs = {k: v for k, v in step.items() if k != "type"}
            results.append({stype: self.execute(stype, sargs)})
        return {"ok": True, "routine": key, "results": results}

    def _tool_look_at_screen(self) -> dict[str, Any]:
        if self.on_screen_request:
            self.on_screen_request()
        return {
            "ok": True,
            "active_window": get_active_window_title(),
            "note": "Screenshot sent to live session.",
        }

    def _tool_get_aaki_diagnostics(self) -> dict[str, Any]:
        cfg = load_config()
        audio_cfg = cfg.get("audio", {}) or {}
        mem = load_memory()
        routines = load_routines()
        model_dir = ROOT_DIR / ".models" / "vosk-model-small-en-us-0.15"
        log_path = ROOT_DIR / "aaki.log"
        recent_issues: list[str] = []
        last_log_lines: list[str] = []
        if log_path.exists():
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            last_log_lines = lines[-8:]
            for line in lines[-60:]:
                if "WARNING" in line or "ERROR" in line or "Traceback" in line:
                    recent_issues.append(line[:200])
        return {
            "ok": True,
            "api_key_configured": bool(get_api_key()),
            "model": cfg.get("model", "gemini-live-1"),
            "voice": cfg.get("voice", "Charon"),
            "echo_guard": bool(audio_cfg.get("echo_guard", True)),
            "idle_timeout_s": int(audio_cfg.get("idle_timeout_s", 45)),
            "wake_word_enabled": bool(cfg.get("wake_word_enabled", True)),
            "wake_word_model_present": model_dir.exists() and any(model_dir.iterdir()),
            "hotkeys": cfg.get("hotkeys", {}),
            "memory_facts_count": len(mem.get("facts", [])),
            "routines_count": len(routines),
            "timer_active": self.timers.progress() is not None,
            "recent_warnings_or_errors": recent_issues[-10:],
            "last_log_lines": last_log_lines,
        }

    def _tool_go_to_sleep(self) -> dict[str, Any]:
        if self.on_sleep_request:
            threading.Timer(1.2, self.on_sleep_request).start()
        return {"ok": True, "note": "Returning to idle after finishing reply."}
