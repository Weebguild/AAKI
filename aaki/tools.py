"""Fast local Windows tools, routines, memory actions, timers, and screen capture for AAKI."""

from __future__ import annotations

import ctypes
import html
import io
import os
import re
import shutil
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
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
    get_api_keys,
    load_config,
    load_memory,
    load_routines,
    save_memory,
)
from aaki import gmail_tool
from aaki.reminders import ReminderManager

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
    """Tracks a single active visual countdown timer with full control (pause/resume/adjust/cancel)."""

    def __init__(self, on_done: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._label = ""
        self._start = 0.0
        self._end = 0.0
        self._total = 0.0
        self._paused_rem: float | None = None
        self._timer: threading.Timer | None = None
        self._on_done = on_done
        self._last_event_kind = ""
        self._last_event_at = 0.0

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused_rem is not None

    def last_event(self) -> tuple[str, float]:
        """Return (event_kind, monotonic_timestamp) for visual recoil impulses."""
        with self._lock:
            return (self._last_event_kind, self._last_event_at)

    def start(self, seconds: int, label: str = "Timer") -> None:
        seconds = max(1, int(seconds))
        with self._lock:
            if self._timer:
                self._timer.cancel()
            self._label = label
            self._paused_rem = None
            self._total = float(seconds)
            self._start = time.monotonic()
            self._end = self._start + self._total
            t = threading.Timer(self._total, self._finish, args=(label,))
            t.daemon = True
            self._timer = t
            t.start()

    def cancel(self) -> bool:
        """Cancel the active countdown timer if one is running or paused."""
        with self._lock:
            had = self._timer is not None or self._end > 0.0 or self._paused_rem is not None
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._end = 0.0
            self._start = 0.0
            self._total = 0.0
            self._paused_rem = None
            self._label = ""
            return had

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if self._paused_rem is not None:
                return {"ok": True, "paused": True, "remaining_seconds": round(self._paused_rem)}
            if not self._end:
                return {"ok": False, "error": "No active timer to pause."}
            rem = max(0.0, self._end - time.monotonic())
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._paused_rem = rem
            self._end = 0.0
            self._last_event_kind = "pause"
            self._last_event_at = time.monotonic()
            return {"ok": True, "paused": True, "remaining_seconds": round(rem), "label": self._label}

    def resume(self) -> dict[str, Any]:
        with self._lock:
            if self._paused_rem is None:
                return {"ok": False, "error": "No paused timer to resume."}
            rem = max(0.5, self._paused_rem)
            self._paused_rem = None
            self._end = time.monotonic() + rem
            self._last_event_kind = "resume"
            self._last_event_at = time.monotonic()
            t = threading.Timer(rem, self._finish, args=(self._label,))
            t.daemon = True
            self._timer = t
            t.start()
            return {"ok": True, "paused": False, "remaining_seconds": round(rem), "label": self._label}

    def adjust(self, delta_seconds: int) -> dict[str, Any]:
        """Add (positive) or subtract (negative) seconds from the active or paused timer."""
        delta = float(int(delta_seconds))
        with self._lock:
            self._last_event_kind = "add" if delta >= 0 else "sub"
            self._last_event_at = time.monotonic()
            if self._paused_rem is not None:
                new_rem = max(1.0, self._paused_rem + delta)
                self._paused_rem = new_rem
                self._total = max(self._total, new_rem)
                return {
                    "ok": True,
                    "paused": True,
                    "remaining_seconds": round(new_rem),
                    "total_seconds": round(self._total),
                    "label": self._label,
                }
            if not self._end:
                return {"ok": False, "error": "No active timer to adjust."}
            now = time.monotonic()
            new_rem = (self._end - now) + delta
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if new_rem <= 0.0:
                label = self._label
                self._end = 0.0
                self._start = 0.0
                self._total = 0.0
                self._label = ""
                trigger_done = True
            else:
                trigger_done = False
                self._total = max(self._total, new_rem)
                self._end = now + new_rem
                t = threading.Timer(new_rem, self._finish, args=(self._label,))
                t.daemon = True
                self._timer = t
                t.start()
        if trigger_done:
            if self._on_done:
                self._on_done(label)
            return {"ok": True, "finished": True, "remaining_seconds": 0}
        return {
            "ok": True,
            "paused": False,
            "remaining_seconds": round(new_rem),
            "total_seconds": round(self._total),
            "label": self._label,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self._paused_rem is not None:
                return {
                    "ok": True,
                    "active": True,
                    "paused": True,
                    "remaining_seconds": round(self._paused_rem),
                    "total_seconds": round(self._total),
                    "label": self._label,
                }
            if not self._end:
                return {"ok": True, "active": False}
            rem = max(0.0, self._end - time.monotonic())
            if rem <= 0:
                return {"ok": True, "active": False}
            return {
                "ok": True,
                "active": True,
                "paused": False,
                "remaining_seconds": round(rem),
                "total_seconds": round(self._total),
                "label": self._label,
            }

    def _finish(self, label: str) -> None:
        with self._lock:
            self._timer = None
            self._end = 0.0
            self._start = 0.0
            self._total = 0.0
            self._paused_rem = None
        if self._on_done:
            self._on_done(label)

    def progress(self) -> float | None:
        """Return remaining fraction (0.0..1.0) or None if no timer is running."""
        info = self.remaining()
        if not info:
            return None
        rem, total = info
        return max(0.0, min(1.0, rem / total))

    def remaining(self) -> tuple[float, float] | None:
        """Return (remaining_seconds, total_seconds) or None if no timer is running."""
        with self._lock:
            if self._paused_rem is not None:
                return (self._paused_rem, max(1.0, self._total))
            if not self._end:
                return None
            total = self._total if self._total > 0 else (self._end - self._start)
            rem = self._end - time.monotonic()
            if rem <= 0 or total <= 0:
                return None
            return (rem, total)


class ToolExecutor:
    """Executes AAKI's local tools and exposes Gemini Live function declarations."""

    def __init__(
        self,
        timers: TimerManager,
        reminders: ReminderManager | None = None,
        on_screen_request: Callable[[], None] | None = None,
        on_sleep_request: Callable[[], None] | None = None,
        on_pin_change: Callable[[bool], None] | None = None,
        on_hide_now: Callable[[], None] | None = None,
        on_vision_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.timers = timers
        self.reminders = reminders
        self.on_screen_request = on_screen_request
        self.on_sleep_request = on_sleep_request
        self.on_pin_change = on_pin_change
        self.on_hide_now = on_hide_now
        self.on_vision_change = on_vision_change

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
                "description": "Start a countdown timer (shows the fisheye chromatic glass timer inside the orb).",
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
                "name": "cancel_timer",
                "description": "Cancel or turn off the currently running countdown timer and morph back to the normal orb. Call when the user says 'cancel timer', 'stop the timer', or 'turn off the timer'.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "adjust_timer",
                "description": "Add (positive delta_seconds) or subtract (negative delta_seconds) time from the active or paused timer. E.g. 'add 2 minutes' -> +120, 'take off 30 seconds' -> -30.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"delta_seconds": {"type": "INTEGER"}},
                    "required": ["delta_seconds"],
                },
            },
            {
                "name": "pause_timer",
                "description": "Pause the active countdown timer.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "resume_timer",
                "description": "Resume a paused countdown timer.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "get_timer_status",
                "description": "Check how much time is left on the active or paused timer.",
                "parameters": {"type": "OBJECT", "properties": {}},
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
            {
                "name": "web_search",
                "description": "Search the live web using DuckDuckGo for news, facts, docs, prices, sports scores, or troubleshooting.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING"},
                        "max_results": {"type": "INTEGER"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "fetch_url",
                "description": "Fetch a webpage URL and return its readable plain text (truncated).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"url": {"type": "STRING"}},
                    "required": ["url"],
                },
            },
            {
                "name": "set_brightness",
                "description": "Set laptop screen brightness (0 to 100).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"level": {"type": "INTEGER"}},
                    "required": ["level"],
                },
            },
            {
                "name": "close_app",
                "description": "Close a running Windows app by process name (e.g. spotify, notepad, chrome). Ask the user for brief confirmation before closing unsaved work.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"app_name": {"type": "STRING"}},
                    "required": ["app_name"],
                },
            },
            {
                "name": "minimize_all",
                "description": "Toggle show desktop (minimize all open windows).",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "switch_window",
                "description": "Bring an open window matching the given title fragment to the foreground.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"title": {"type": "STRING"}},
                    "required": ["title"],
                },
            },
            {
                "name": "take_screenshot",
                "description": "Save a PNG screenshot of the primary screen to Pictures/AAKI.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "open_folder",
                "description": "Open a common folder (downloads, documents, desktop, pictures, home, aaki) or an explicit folder path in File Explorer.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"folder": {"type": "STRING"}},
                    "required": ["folder"],
                },
            },
            {
                "name": "search_files",
                "description": "Search for files by partial name inside Downloads, Documents, Desktop, or an explicit folder.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING"},
                        "folder": {"type": "STRING"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "read_local_file",
                "description": "Read a local text/code/markdown file (first ~4000 chars) so you can summarize or explain it.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"path": {"type": "STRING"}},
                    "required": ["path"],
                },
            },
            {
                "name": "set_reminder",
                "description": "Save a persistent reminder for a specific local date/time (ISO format like '2026-12-27T23:00'). Survives restarts.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "text": {"type": "STRING"},
                        "due_iso": {"type": "STRING"},
                    },
                    "required": ["text", "due_iso"],
                },
            },
            {
                "name": "list_reminders",
                "description": "List all upcoming saved reminders.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "delete_reminder",
                "description": "Delete a saved reminder by id or matching text.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING"}},
                    "required": ["query"],
                },
            },
            {
                "name": "check_inbox",
                "description": "Check the user's Gmail inbox for recent or unread emails (read-only).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "limit": {"type": "INTEGER"},
                        "unread_only": {"type": "BOOLEAN"},
                    },
                },
            },
            {
                "name": "search_emails",
                "description": "Search Gmail inbox by sender or subject.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "query": {"type": "STRING"},
                        "limit": {"type": "INTEGER"},
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "draft_email",
                "description": "Save a draft email in Gmail Drafts (never sends automatically).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "to": {"type": "STRING"},
                        "subject": {"type": "STRING"},
                        "body": {"type": "STRING"},
                    },
                    "required": ["to", "subject", "body"],
                },
            },
            {
                "name": "stay_on_screen",
                "description": "Pin the AAKI orb so it stays visible on screen instead of auto-hiding after returning to idle. Call when the user says 'stay on screen', 'don't disappear', or 'pin yourself'.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "allow_auto_hide",
                "description": "Unpin the AAKI orb, end the active voice session, and immediately dissolve the orb into the background. Call whenever the user says 'disappear', 'hide', 'go away', 'vanish', 'you can hide now', or 'go back to background'.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "enter_vision_mode",
                "description": "Switch AAKI into live Vision Mode (magnetic lens eye shader) and watch the user's screen continuously by sending periodic screen snapshots. Call when the user says 'watch my screen', 'switch to vision mode', 'enter vision mode', 'eye mode', or 'keep looking at my screen'.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "exit_vision_mode",
                "description": "Exit Vision Mode and morph smoothly back to the normal liquid-chrome orb. Call when the user says 'stop watching my screen', 'exit vision mode', 'leave vision mode', or 'back to normal mode'.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "paste_text",
                "description": "Copy text to the clipboard and paste it into the currently focused window via Ctrl+V.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"text": {"type": "STRING"}},
                    "required": ["text"],
                },
            },
            {
                "name": "search_youtube",
                "description": "Open YouTube directly to a search query.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING"}},
                    "required": ["query"],
                },
            },
            {
                "name": "snap_window",
                "description": "Snap an open window to left, right, maximize, minimize, or center on the primary monitor.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING"},
                        "position": {"type": "STRING", "description": "One of: left, right, maximize, minimize, center"},
                    },
                    "required": ["title", "position"],
                },
            },
            {
                "name": "open_project",
                "description": "Open a local project/repo folder in VS Code by name (e.g. AAKI, portfolio) or path.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
            {
                "name": "git_status",
                "description": "Get branch, changed files, and last commit of a local git repo.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"name": {"type": "STRING"}},
                    "required": ["name"],
                },
            },
            {
                "name": "open_system_toggle",
                "description": "Open a Windows quick-settings page: bluetooth, wifi, night_light, dnd, battery, display, sound, or power.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"setting": {"type": "STRING"}},
                    "required": ["setting"],
                },
            },
            {
                "name": "top_processes",
                "description": "List the top 5 running processes by RAM or CPU usage.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"by": {"type": "STRING", "description": "ram or cpu"}},
                },
            },
            {
                "name": "organize_downloads",
                "description": "Sort files in Downloads into category subfolders. Use dry_run=true first to preview before moving.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"dry_run": {"type": "BOOLEAN"}},
                },
            },
            {
                "name": "sleep_pc",
                "description": "Put the Windows PC to sleep. Only call after the user confirms.",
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

    def _tool_cancel_timer(self) -> dict[str, Any]:
        cancelled = self.timers.cancel()
        return {"ok": True, "cancelled": cancelled}

    def _tool_adjust_timer(self, delta_seconds: int) -> dict[str, Any]:
        return self.timers.adjust(delta_seconds)

    def _tool_pause_timer(self) -> dict[str, Any]:
        return self.timers.pause()

    def _tool_resume_timer(self) -> dict[str, Any]:
        return self.timers.resume()

    def _tool_get_timer_status(self) -> dict[str, Any]:
        return self.timers.status()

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
            "api_keys_count": len(get_api_keys()),
            "gmail_configured": gmail_tool.is_configured(),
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
            self.on_sleep_request()
        return {"ok": True, "note": "Returning to idle after finishing reply."}

    def _tool_web_search(self, query: str, max_results: int = 5) -> dict[str, Any]:
        from ddgs import DDGS

        limit = max(1, min(8, int(max_results)))
        with DDGS() as ddgs:
            hits = list(ddgs.text(query.strip(), max_results=limit))
        results = [
            {
                "title": h.get("title", ""),
                "url": h.get("href", ""),
                "snippet": h.get("body", "")[:320],
            }
            for h in hits
        ]
        return {"ok": True, "query": query, "results": results}

    def _tool_fetch_url(self, url: str) -> dict[str, Any]:
        target = url.strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            resp = client.get(target, headers={"User-Agent": "Mozilla/5.0 AAKI/0.2"})
            resp.raise_for_status()
            raw = resp.text
        cleaned = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
        cleaned = re.sub(r"(?s)<[^>]+>", " ", cleaned)
        cleaned = html.unescape(re.sub(r"\s+", " ", cleaned)).strip()
        return {"ok": True, "url": target, "text": cleaned[:4000]}

    def _tool_set_brightness(self, level: int) -> dict[str, Any]:
        import screen_brightness_control as sbc

        lvl = max(0, min(100, int(level)))
        sbc.set_brightness(lvl)
        return {"ok": True, "brightness": lvl}

    def _tool_close_app(self, app_name: str) -> dict[str, Any]:
        target = app_name.strip().lower()
        killed = 0
        for proc in psutil.process_iter(["name"]):
            pname = (proc.info.get("name") or "").lower()
            if target and (target in pname):
                try:
                    proc.terminate()
                    killed += 1
                except Exception:
                    pass
        return {"ok": killed > 0, "app": app_name, "closed_count": killed}

    def _tool_minimize_all(self) -> dict[str, Any]:
        user32 = ctypes.windll.user32
        vk_lwin = 0x5B
        vk_d = 0x44
        user32.keybd_event(vk_lwin, 0, 0, 0)
        user32.keybd_event(vk_d, 0, 0, 0)
        user32.keybd_event(vk_d, 0, _KEYEVENTF_KEYUP, 0)
        user32.keybd_event(vk_lwin, 0, _KEYEVENTF_KEYUP, 0)
        return {"ok": True, "action": "minimize_all"}

    def _tool_switch_window(self, title: str) -> dict[str, Any]:
        needle = title.strip().lower()
        user32 = ctypes.windll.user32
        matched_hwnd = 0
        matched_title = ""

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd: int, lparam: int) -> bool:
            nonlocal matched_hwnd, matched_title
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if needle in buf.value.lower():
                matched_hwnd = hwnd
                matched_title = buf.value
                return False
            return True

        user32.EnumWindows(enum_cb, 0)
        if not matched_hwnd:
            return {"ok": False, "error": f"No visible window matching: {title}"}
        user32.ShowWindow(matched_hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(matched_hwnd)
        return {"ok": True, "window": matched_title}

    def _tool_take_screenshot(self) -> dict[str, Any]:
        out_dir = Path.home() / "Pictures" / "AAKI"
        out_dir.mkdir(parents=True, exist_ok=True)
        fname = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        out_path = out_dir / fname
        with mss.mss() as sct:
            raw = sct.grab(sct.monitors[1])
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        img.save(out_path, format="PNG")
        return {"ok": True, "path": str(out_path)}

    def _resolve_folder(self, folder: str) -> Path:
        home = Path.home()
        aliases = {
            "downloads": home / "Downloads",
            "documents": home / "Documents",
            "desktop": home / "Desktop",
            "pictures": home / "Pictures",
            "home": home,
            "aaki": ROOT_DIR,
            "scratch": home / ".gemini" / "antigravity" / "scratch",
        }
        key = folder.strip().lower()
        return aliases.get(key, Path(os.path.expandvars(folder.strip())).expanduser())

    def _tool_open_folder(self, folder: str) -> dict[str, Any]:
        path = self._resolve_folder(folder)
        if not path.exists():
            return {"ok": False, "error": f"Folder not found: {path}"}
        os.startfile(str(path))
        return {"ok": True, "path": str(path)}

    def _tool_search_files(self, query: str, folder: str = "downloads") -> dict[str, Any]:
        base = self._resolve_folder(folder)
        if not base.exists():
            return {"ok": False, "error": f"Folder not found: {base}"}
        needle = query.strip().lower()
        matches: list[dict[str, Any]] = []
        for root, _, files in os.walk(base):
            for fname in files:
                if needle in fname.lower():
                    p = Path(root) / fname
                    try:
                        stat = p.stat()
                        matches.append(
                            {
                                "name": fname,
                                "path": str(p),
                                "modified": datetime.fromtimestamp(stat.st_mtime).strftime(
                                    "%Y-%m-%d %H:%M"
                                ),
                            }
                        )
                    except Exception:
                        matches.append({"name": fname, "path": str(p)})
                if len(matches) >= 12:
                    break
            if len(matches) >= 12:
                break
        return {"ok": True, "folder": str(base), "matches": matches}

    def _tool_read_local_file(self, path: str) -> dict[str, Any]:
        p = Path(os.path.expandvars(path.strip())).expanduser()
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": f"File not found: {p}"}
        text = p.read_text(encoding="utf-8", errors="replace")
        return {"ok": True, "path": str(p), "text": text[:4000]}

    def _tool_set_reminder(self, text: str, due_iso: str) -> dict[str, Any]:
        if not self.reminders:
            return {"ok": False, "error": "Reminder manager unavailable."}
        item = self.reminders.add(text, due_iso)
        return {"ok": True, "reminder": item}

    def _tool_list_reminders(self) -> dict[str, Any]:
        if not self.reminders:
            return {"ok": True, "reminders": []}
        return {"ok": True, "reminders": self.reminders.list_all()}

    def _tool_delete_reminder(self, query: str) -> dict[str, Any]:
        if not self.reminders:
            return {"ok": False, "error": "Reminder manager unavailable."}
        removed = self.reminders.delete(query)
        return {"ok": True, "removed": removed}

    def _tool_check_inbox(self, limit: int = 5, unread_only: bool = True) -> dict[str, Any]:
        return gmail_tool.check_inbox(limit=limit, unread_only=unread_only)

    def _tool_search_emails(self, query: str, limit: int = 5) -> dict[str, Any]:
        return gmail_tool.search_emails(query=query, limit=limit)

    def _tool_draft_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        return gmail_tool.draft_email(to=to, subject=subject, body=body)

    def _tool_stay_on_screen(self) -> dict[str, Any]:
        if self.on_pin_change:
            self.on_pin_change(True)
        return {"ok": True, "pinned": True, "note": "Orb will stay visible on screen."}

    def _tool_allow_auto_hide(self) -> dict[str, Any]:
        if self.on_pin_change:
            self.on_pin_change(False)
        if self.on_hide_now:
            self.on_hide_now()
        elif self.on_sleep_request:
            self.on_sleep_request()
        return {"ok": True, "pinned": False, "note": "Will dissolve immediately after finishing reply."}

    def _tool_enter_vision_mode(self) -> dict[str, Any]:
        if self.on_vision_change:
            self.on_vision_change(True)
        return {"ok": True, "vision_mode": True, "note": "Entered live Vision Mode; watching screen."}

    def _tool_exit_vision_mode(self) -> dict[str, Any]:
        if self.on_vision_change:
            self.on_vision_change(False)
        return {"ok": True, "vision_mode": False, "note": "Exited Vision Mode; back to normal orb."}

    def _find_window_hwnd(self, title: str) -> tuple[int, str]:
        needle = title.strip().lower()
        user32 = ctypes.windll.user32
        matched_hwnd = 0
        matched_title = ""

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd: int, lparam: int) -> bool:
            nonlocal matched_hwnd, matched_title
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if needle in buf.value.lower():
                matched_hwnd = hwnd
                matched_title = buf.value
                return False
            return True

        user32.EnumWindows(enum_cb, 0)
        return matched_hwnd, matched_title

    def _resolve_project(self, name: str) -> Path:
        raw = name.strip()
        p = Path(os.path.expandvars(raw)).expanduser()
        if p.exists():
            return p
        scratch = Path.home() / ".gemini" / "antigravity" / "scratch"
        for base in (scratch, Path.home(), Path.home() / "Desktop", Path.home() / "Documents"):
            if not base.exists():
                continue
            cand = base / raw
            if cand.exists():
                return cand
            for child in base.iterdir():
                if child.is_dir() and raw.lower() in child.name.lower():
                    return child
        return scratch / raw

    def _tool_paste_text(self, text: str) -> dict[str, Any]:
        pyperclip.copy(text)
        time.sleep(0.08)
        user32 = ctypes.windll.user32
        vk_ctrl, vk_v = 0x11, 0x56
        user32.keybd_event(vk_ctrl, 0, 0, 0)
        user32.keybd_event(vk_v, 0, 0, 0)
        user32.keybd_event(vk_v, 0, _KEYEVENTF_KEYUP, 0)
        user32.keybd_event(vk_ctrl, 0, _KEYEVENTF_KEYUP, 0)
        return {"ok": True, "pasted_chars": len(text)}

    def _tool_search_youtube(self, query: str) -> dict[str, Any]:
        from urllib.parse import quote_plus

        url = f"https://www.youtube.com/results?search_query={quote_plus(query.strip())}"
        webbrowser.open(url)
        return {"ok": True, "url": url}

    def _tool_snap_window(self, title: str, position: str) -> dict[str, Any]:
        hwnd, full_title = self._find_window_hwnd(title)
        if not hwnd:
            return {"ok": False, "error": f"No visible window matching: {title}"}
        user32 = ctypes.windll.user32
        pos = position.strip().lower()
        if pos == "maximize":
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        elif pos == "minimize":
            user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        else:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1) - 48  # leave taskbar room
            if pos == "left":
                user32.MoveWindow(hwnd, 0, 0, sw // 2, sh, True)
            elif pos == "right":
                user32.MoveWindow(hwnd, sw // 2, 0, sw // 2, sh, True)
            elif pos == "center":
                w, h = int(sw * 0.72), int(sh * 0.78)
                user32.MoveWindow(hwnd, (sw - w) // 2, (sh - h) // 2, w, h, True)
            else:
                return {"ok": False, "error": f"Unknown position: {position}"}
            user32.SetForegroundWindow(hwnd)
        return {"ok": True, "window": full_title, "position": pos}

    def _tool_open_project(self, name: str) -> dict[str, Any]:
        path = self._resolve_project(name)
        if not path.exists():
            return {"ok": False, "error": f"Project not found: {name}"}
        subprocess.Popen(
            ["cmd", "/c", "code", str(path)],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "opened": str(path)}

    def _tool_git_status(self, name: str) -> dict[str, Any]:
        path = self._resolve_project(name)
        if not path.exists():
            return {"ok": False, "error": f"Repo not found: {name}"}
        branch = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(path), "status", "-s"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip().splitlines()
        last_commit = subprocess.run(
            ["git", "-C", str(path), "log", "-1", "--oneline"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        return {
            "ok": True,
            "repo": str(path),
            "branch": branch,
            "changed_count": len(status),
            "changed": status[:10],
            "last_commit": last_commit,
        }

    def _tool_open_system_toggle(self, setting: str) -> dict[str, Any]:
        pages = {
            "bluetooth": "ms-settings:bluetooth",
            "wifi": "ms-settings:network-wifi",
            "night_light": "ms-settings:nightlight",
            "night light": "ms-settings:nightlight",
            "dnd": "ms-settings:quiethours",
            "do not disturb": "ms-settings:quiethours",
            "battery": "ms-settings:batterysaver",
            "display": "ms-settings:display",
            "sound": "ms-settings:sound",
            "power": "ms-settings:powersleep",
        }
        key = setting.strip().lower()
        uri = pages.get(key)
        if not uri:
            return {"ok": False, "error": f"Unknown setting: {setting}"}
        os.startfile(uri)
        return {"ok": True, "opened": key}

    def _tool_top_processes(self, by: str = "ram") -> dict[str, Any]:
        mode = (by or "ram").strip().lower()
        procs: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
            try:
                info = proc.info
                mem_mb = (info["memory_info"].rss / (1024 * 1024)) if info.get("memory_info") else 0.0
                procs.append(
                    {
                        "name": info.get("name", ""),
                        "ram_mb": round(mem_mb),
                        "cpu_percent": round(info.get("cpu_percent") or 0.0, 1),
                    }
                )
            except Exception:
                continue
        key = "cpu_percent" if mode == "cpu" else "ram_mb"
        procs.sort(key=lambda x: x[key], reverse=True)
        return {"ok": True, "by": mode, "top": procs[:5]}

    def _tool_organize_downloads(self, dry_run: bool = True) -> dict[str, Any]:
        dl = Path.home() / "Downloads"
        if not dl.exists():
            return {"ok": False, "error": "Downloads folder not found."}
        cats = {
            "Images": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"},
            "Documents": {".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".pptx", ".csv"},
            "Videos": {".mp4", ".mkv", ".mov", ".webm", ".avi"},
            "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
            "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
            "Installers": {".exe", ".msi", ".msix", ".apk"},
            "Code": {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".html", ".css"},
        }
        plan: dict[str, int] = {}
        moved = 0
        for item in dl.iterdir():
            if not item.is_file():
                continue
            ext = item.suffix.lower()
            target_cat = next((c for c, exts in cats.items() if ext in exts), None)
            if not target_cat:
                continue
            plan[target_cat] = plan.get(target_cat, 0) + 1
            if not dry_run:
                dest_dir = dl / target_cat
                dest_dir.mkdir(exist_ok=True)
                dest = dest_dir / item.name
                if not dest.exists():
                    shutil.move(str(item), str(dest))
                    moved += 1
        return {"ok": True, "dry_run": dry_run, "counts": plan, "moved": moved}

    def _tool_sleep_pc(self) -> dict[str, Any]:
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        return {"ok": True, "sleeping": True}
