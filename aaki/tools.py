"""Fast local Windows tools, routines, memory actions, timers, and screen capture for AAKI."""

from __future__ import annotations

import ctypes
import io
import json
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
    save_routines,
)
from aaki import file_ops, form_bridge, gmail_tool, profile as profile_vault
from aaki.dictation import _paste_preserving_clipboard
from aaki.reminders import ReminderManager
from aaki.screen_text import click_screen, edit_active_text, locate_text_box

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
    "phone link": "ms-phone:",
    "phone": "ms-phone:",
    "your phone": "ms-phone:",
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


def capture_screen_jpeg(max_width: int = 1024, quality: int = 60) -> bytes:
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
        on_ghost_change: Callable[[bool], None] | None = None,
        on_hide_now: Callable[[], None] | None = None,
        on_vision_change: Callable[[bool], None] | None = None,
        on_preview_state: Callable[[str, float], None] | None = None,
        on_start_dictation: Callable[[bool], None] | None = None,
        get_key_status: Callable[[], dict[str, Any]] | None = None,
        clip_history: Any | None = None,
    ) -> None:
        self.timers = timers
        self.reminders = reminders
        self.on_screen_request = on_screen_request
        self.on_sleep_request = on_sleep_request
        self.on_pin_change = on_pin_change
        self.on_ghost_change = on_ghost_change
        self.on_hide_now = on_hide_now
        self.on_vision_change = on_vision_change
        self.on_preview_state = on_preview_state
        self.on_start_dictation = on_start_dictation
        self.get_key_status = get_key_status
        self.clip_history = clip_history

    def declarations(self) -> list[dict[str, Any]]:
        """Compact 36-tool schema tuned for low per-session token overhead."""
        return [
            {"name": "open_app", "description": "Open Windows app or settings page (chrome/vscode/spotify/bluetooth/wifi/night light/dnd/battery/display/sound/power).", "parameters": {"type": "OBJECT", "properties": {"app_name": {"type": "STRING"}}, "required": ["app_name"]}},
            {"name": "close_app", "description": "Close app by name.", "parameters": {"type": "OBJECT", "properties": {"app_name": {"type": "STRING"}}, "required": ["app_name"]}},
            {"name": "open_url", "description": "Open URL in browser.", "parameters": {"type": "OBJECT", "properties": {"url": {"type": "STRING"}}, "required": ["url"]}},
            {"name": "search_youtube", "description": "Search YouTube.", "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}, "required": ["query"]}},
            {"name": "snap_window", "description": "Windows app action: focus/last/list/left/right/maximize/minimize/center/show_desktop. 'last' Alt+Tabs to previously used app; 'list' lists running app windows.", "parameters": {"type": "OBJECT", "properties": {"position": {"type": "STRING"}, "title": {"type": "STRING"}}, "required": ["position"]}},
            {"name": "set_volume", "description": "Volume: up/down/mute or level 0-100.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "level": {"type": "INTEGER"}}, "required": ["action"]}},
            {"name": "set_brightness", "description": "Screen brightness 0-100.", "parameters": {"type": "OBJECT", "properties": {"level": {"type": "INTEGER"}}, "required": ["level"]}},
            {"name": "media_control", "description": "Media: play/pause/toggle/next/previous/restart/seek_forward/seek_back/now_playing/play_query.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "query": {"type": "STRING"}, "app": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "get_system_status", "description": "CPU, RAM, battery, active window.", "parameters": {"type": "OBJECT", "properties": {}}},
            {"name": "top_processes", "description": "Top 5 processes by ram or cpu.", "parameters": {"type": "OBJECT", "properties": {"by": {"type": "STRING"}}}},
            {"name": "power_action", "description": "lock or sleep PC (confirm first).", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "get_weather", "description": "Current weather for city.", "parameters": {"type": "OBJECT", "properties": {"city": {"type": "STRING"}}}},
            {"name": "web_search", "description": "Search web via DuckDuckGo.", "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}, "max_results": {"type": "INTEGER"}}, "required": ["query"]}},
            {"name": "get_clipboard", "description": "Read Windows clipboard text.", "parameters": {"type": "OBJECT", "properties": {}}},
            {"name": "clipboard_history", "description": "Clipboard Time Machine (local ring buffer, skips secrets): action='list'|'copy'|'paste'|'clear'. Filter by kind ('url'|'code'|'email'|'text'), source app, query, or 1-based index.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "index": {"type": "INTEGER"}, "limit": {"type": "INTEGER"}, "kind": {"type": "STRING"}, "source": {"type": "STRING"}, "query": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "text_transform", "description": "Selected-Text Magic: reads highlighted text (or clipboard fallback), transforms fast via Groq/Gemini, and routes output. action='rewrite'|'fix_grammar'|'summarize'|'translate'|'explain'|'reply'. output_mode='replace'|'paste'|'copy'|'speak'.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "instruction": {"type": "STRING"}, "output_mode": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "start_dictation", "description": "Enter Gemini Flash dictation mode (auto-returns after chime). press_enter=true to send.", "parameters": {"type": "OBJECT", "properties": {"press_enter": {"type": "BOOLEAN"}}}},
            {"name": "clipboard_write", "description": "Copy/paste/edit text in active or vision-targeted box. target='box name' finds & clicks it via Vision and detects any Send button. action='clear'|'undo'|'delete_word'|'backspace'|'select_all'|'send'. count repeats undo/delete_word/backspace. If has_send_button=true and press_enter=false, ask user if they want to send.", "parameters": {"type": "OBJECT", "properties": {"text": {"type": "STRING"}, "target": {"type": "STRING"}, "action": {"type": "STRING"}, "count": {"type": "INTEGER"}, "auto_paste": {"type": "BOOLEAN"}, "replace_all": {"type": "BOOLEAN"}, "press_enter": {"type": "BOOLEAN"}, "restore_clipboard": {"type": "BOOLEAN"}}}},
            {"name": "profile", "description": "Manage local autofill profile.json (never stores passwords/OTPs/cards/IDs). action='set'|'get'|'summary'|'delete'; dotted keys ok (e.g. email, address.city, education.institution, links.github, custom.branch).", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "key": {"type": "STRING"}, "value": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "fill_form", "description": "Fill, inspect, or undo the active Zen/Firefox browser tab's form using profile.json via local DOM bridge (skips already-filled fields unless overwrite=true, never auto-submits or touches sensitive fields). mode='fill'|'inspect'|'undo'.", "parameters": {"type": "OBJECT", "properties": {"mode": {"type": "STRING"}, "overwrite": {"type": "BOOLEAN"}}}},
            {"name": "open_path", "description": "Open folder/project in focus on main screen (in_vscode=true for VS Code).", "parameters": {"type": "OBJECT", "properties": {"target": {"type": "STRING"}, "in_vscode": {"type": "BOOLEAN"}}, "required": ["target"]}},
            {"name": "browser_tab", "description": "Zen/Firefox tabs: action='last'|'switch'|'list'; query=tab title or URL keyword for 'switch'.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "query": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "do_not_disturb", "description": "Windows Do Not Disturb: action='on'|'off'|'toggle'|'status'.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "file_action", "description": "Explorer file concierge: action='latest'|'copy'|'cut'|'paste'|'move' on latest (or query-matched) entry in folder (default last opened or downloads). paste/move puts the copied/cut (or latest) item into destination folder.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "folder": {"type": "STRING"}, "destination": {"type": "STRING"}, "query": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "search_files", "description": "Find files by name in folder.", "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}, "folder": {"type": "STRING"}}, "required": ["query"]}},
            {"name": "organize_downloads", "description": "Sort Downloads (dry_run=true previews).", "parameters": {"type": "OBJECT", "properties": {"dry_run": {"type": "BOOLEAN"}}}},
            {"name": "git_status", "description": "Branch, changes & last commit.", "parameters": {"type": "OBJECT", "properties": {"name": {"type": "STRING"}}, "required": ["name"]}},
            {"name": "look_at_screen", "description": "Send one screen snapshot.", "parameters": {"type": "OBJECT", "properties": {}}},
            {"name": "vision_mode", "description": "Toggle continuous Vision Mode.", "parameters": {"type": "OBJECT", "properties": {"enabled": {"type": "BOOLEAN"}}, "required": ["enabled"]}},
            {"name": "set_timer", "description": "Start countdown timer.", "parameters": {"type": "OBJECT", "properties": {"seconds": {"type": "INTEGER"}, "label": {"type": "STRING"}}, "required": ["seconds"]}},
            {"name": "adjust_timer", "description": "Add/subtract timer seconds.", "parameters": {"type": "OBJECT", "properties": {"delta_seconds": {"type": "INTEGER"}}, "required": ["delta_seconds"]}},
            {"name": "control_timer", "description": "Timer: pause/resume/cancel/status.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "reminder", "description": "Reminders: set/list/update/snooze/complete/delete; repeat, priority, minutes.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "text": {"type": "STRING"}, "due_iso": {"type": "STRING"}, "query": {"type": "STRING"}, "repeat": {"type": "STRING"}, "priority": {"type": "STRING"}, "minutes": {"type": "INTEGER"}}, "required": ["action"]}},
            {"name": "add_note", "description": "Append note to notes.md.", "parameters": {"type": "OBJECT", "properties": {"text": {"type": "STRING"}}, "required": ["text"]}},
            {"name": "memory", "description": "Memory: add/remove fact.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "text": {"type": "STRING"}}, "required": ["action", "text"]}},
            {"name": "run_routine", "description": "Manage/run custom routines.yaml macros. action='run'|'save'|'list'|'delete'. For 'save', pass name, description, and actions JSON string (array of objects with 'type' + tool args). Only run routines the user explicitly asked for.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "name": {"type": "STRING"}, "description": {"type": "STRING"}, "actions_json": {"type": "STRING"}}}},
            {"name": "check_inbox", "description": "Read/search Gmail (read-only).", "parameters": {"type": "OBJECT", "properties": {"limit": {"type": "INTEGER"}, "unread_only": {"type": "BOOLEAN"}, "query": {"type": "STRING"}}}},
            {"name": "draft_email", "description": "Save Gmail draft (never sends).", "parameters": {"type": "OBJECT", "properties": {"to": {"type": "STRING"}, "subject": {"type": "STRING"}, "body": {"type": "STRING"}}, "required": ["to", "subject", "body"]}},
            {"name": "phone_action", "description": "Phone Link: open, call, sms (pre-fill), search (fuzzy/Hinglish), save_contact, list_contacts, delete_contact. Confirm before calling.", "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}, "contact": {"type": "STRING"}, "number": {"type": "STRING"}, "message": {"type": "STRING"}}, "required": ["action"]}},
            {"name": "orb_visibility", "description": "Orb: pin/hide/ghost/solid.", "parameters": {"type": "OBJECT", "properties": {"mode": {"type": "STRING"}}, "required": ["mode"]}},
            {"name": "get_aaki_diagnostics", "description": "Health, active API key #/total, cooldowns & logs.", "parameters": {"type": "OBJECT", "properties": {}}},
            {"name": "preview_state", "description": "Visual preview (N sec): idle/connecting/listening/thinking/speaking/muted/error/vision/timer/dictation/appear/disappear.", "parameters": {"type": "OBJECT", "properties": {"state": {"type": "STRING"}, "seconds": {"type": "NUMBER"}}, "required": ["state"]}},
            {"name": "go_to_sleep", "description": "End voice session and return to idle after reply (on bye/stop listening).", "parameters": {"type": "OBJECT", "properties": {}}},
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
        settings_pages = {
            "bluetooth": "ms-settings:bluetooth",
            "wifi": "ms-settings:network-wifi",
            "wi-fi": "ms-settings:network-wifi",
            "night_light": "ms-settings:nightlight",
            "night light": "ms-settings:nightlight",
            "dnd": "ms-settings:quiethours",
            "do not disturb": "ms-settings:quiethours",
            "battery": "ms-settings:batterysaver",
            "display": "ms-settings:display",
            "sound": "ms-settings:sound",
            "power": "ms-settings:powersleep",
        }
        if key in settings_pages:
            os.startfile(settings_pages[key])
            return {"ok": True, "opened": key}
        target = _APP_ALIASES.get(key, app_name.strip())
        if target.endswith(":"):
            os.startfile(target)
            return {"ok": True, "opened": app_name}
        # If target is on PATH or a direct executable path, launch directly.
        if shutil.which(target) or Path(target).exists():
            subprocess.Popen(
                ["cmd", "/c", "start", "", target],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"ok": True, "opened": app_name}
        # Otherwise fuzzy-match Start Menu shortcuts (.lnk) so installed apps launch reliably.
        lnk = self._find_start_menu_shortcut(key)
        if lnk is not None:
            os.startfile(str(lnk))
            return {"ok": True, "opened": lnk.stem, "path": str(lnk)}
        # Last resort: hand off to Windows shell (handles protocol/app-paths registry entries).
        subprocess.Popen(
            ["cmd", "/c", "start", "", target],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "opened": app_name}

    def _find_start_menu_shortcut(self, query: str) -> Path | None:
        from difflib import SequenceMatcher

        def _norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

        q = _norm(query)
        if not q:
            return None
        q_tokens = q.split()
        roots = [
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        best_score = 0.0
        best_path: Path | None = None
        for root in roots:
            if not root.exists():
                continue
            for p in root.rglob("*.lnk"):
                stem = _norm(p.stem)
                if not stem:
                    continue
                if "uninstall" in stem:
                    continue
                if stem == q:
                    return p
                score = 0.0
                if q in stem:
                    score = 0.88 + 0.08 * (len(q) / max(1, len(stem)))
                elif all(tok in stem for tok in q_tokens):
                    score = 0.82
                else:
                    score = SequenceMatcher(None, q, stem).ratio()
                if score > best_score:
                    best_score = score
                    best_path = p
        return best_path if best_score >= 0.62 else None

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

    def _list_media_windows(self) -> list[dict[str, str]]:
        user32 = ctypes.windll.user32
        found: list[dict[str, str]] = []
        media_hints = ("spotify", "youtube", "netflix", "prime video", "vlc", "soundcloud", "music")

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd: int, lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            low = title.lower()
            if any(h in low for h in media_hints) and low not in ("spotify free", "spotify premium", "spotify"):
                found.append({"title": title})
            return True

        user32.EnumWindows(enum_cb, 0)
        return found

    def _tool_media_control(self, action: str, query: str = "", app: str = "") -> dict[str, Any]:
        from urllib.parse import quote_plus

        act = action.strip().lower()
        if act in ("play", "pause", "toggle", "play/pause"):
            _tap_vk(_VK_MEDIA_PLAY_PAUSE, 1)
            return {"ok": True, "action": act}
        if act in ("next", "skip"):
            _tap_vk(_VK_MEDIA_NEXT, 1)
            return {"ok": True, "action": "next"}
        if act in ("previous", "prev", "back"):
            _tap_vk(_VK_MEDIA_PREV, 1)
            return {"ok": True, "action": "previous"}
        if act == "restart":
            _tap_vk(_VK_MEDIA_PREV, 1)
            time.sleep(0.08)
            _tap_vk(_VK_MEDIA_PREV, 1)
            return {"ok": True, "action": "restart"}
        if act in ("seek_forward", "forward", "ff"):
            _tap_vk(0x27, 2)  # Right arrow (YouTube/VLC/browsers seek +10s)
            return {"ok": True, "action": "seek_forward"}
        if act in ("seek_back", "rewind", "rw"):
            _tap_vk(0x25, 2)  # Left arrow (-10s)
            return {"ok": True, "action": "seek_back"}
        if act in ("now_playing", "current", "status"):
            items = self._list_media_windows()
            return {"ok": True, "playing_windows": items[:5]}
        if act in ("play_query", "search_play"):
            q = query.strip()
            if not q:
                return {"ok": False, "error": "Provide a song/video query."}
            target_app = (app or "").strip().lower()
            if target_app == "spotify":
                uri = f"spotify:search:{quote_plus(q)}"
                os.startfile(uri)
                return {"ok": True, "app": "spotify", "query": q}
            url = f"https://www.youtube.com/results?search_query={quote_plus(q)}"
            webbrowser.open(url)
            return {"ok": True, "app": "youtube", "query": q, "url": url}
        return {"ok": False, "error": f"Unknown media action: {action}"}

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

    def _tool_run_routine(
        self,
        name: str = "",
        action: str = "run",
        description: str = "",
        actions_json: str = "",
    ) -> dict[str, Any]:
        routines = load_routines()
        act = (action or "run").strip().lower()
        key = (name or "").strip().lower()

        if act == "list":
            return {
                "ok": True,
                "count": len(routines),
                "routines": {k: (v.get("description", "") if isinstance(v, dict) else "") for k, v in routines.items()},
            }

        if act in ("save", "create", "add", "update"):
            if not key:
                return {"ok": False, "error": "Provide a routine name."}
            try:
                parsed = json.loads(actions_json) if actions_json else []
            except Exception as exc:
                return {"ok": False, "error": f"Invalid actions_json: {exc}"}
            if not isinstance(parsed, list) or not parsed:
                return {"ok": False, "error": "Provide a non-empty list of actions with a 'type' field."}
            routines[key] = {
                "description": (description or f"Custom routine: {key}").strip(),
                "actions": parsed,
            }
            save_routines(routines)
            return {"ok": True, "saved": key, "action_count": len(parsed)}

        if act in ("delete", "remove", "clear"):
            if not key:
                return {"ok": False, "error": "Provide a routine name to delete."}
            if key not in routines:
                return {"ok": False, "error": f"Routine not found: {name}"}
            del routines[key]
            save_routines(routines)
            return {"ok": True, "deleted": key}

        if not routines:
            return {"ok": False, "error": "No routines saved yet. Ask me to create one first."}
        if not key:
            return {"ok": False, "error": "Provide a routine name to run."}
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
        key_status = (
            self.get_key_status()
            if self.get_key_status
            else {"active_key_number": 0, "total_keys": len(get_api_keys()), "cooling_down_keys": []}
        )
        return {
            "ok": True,
            "api_key_configured": bool(get_api_key()),
            "api_keys_count": len(get_api_keys()),
            "api_key_status": key_status,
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

    def _list_app_windows(self) -> list[tuple[int, str]]:
        """Return visible top-level Windows app windows in MRU Z-order (skips tool overlays & AAKI)."""
        user32 = ctypes.windll.user32
        gwl_exstyle = -20
        ws_ex_toolwindow = 0x00000080
        skip_titles = {"program manager", "windows input experience", "settings", "aaki", "aaki launcher"}
        items: list[tuple[int, str]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindowLongW(hwnd, gwl_exstyle) & ws_ex_toolwindow:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title.lower() in skip_titles:
                return True
            items.append((int(hwnd), title))
            return True

        user32.EnumWindows(enum_cb, 0)
        return items

    def _tool_switch_window(self, title: str) -> dict[str, Any]:
        needle = title.strip().lower()
        for hwnd, full_title in self._list_app_windows():
            if needle in full_title.lower():
                file_ops._force_foreground(hwnd)
                return {"ok": True, "window": full_title}
        return {"ok": False, "error": f"No visible window matching: {title}"}

    def _resolve_folder(self, folder: str) -> Path:
        home = Path.home()
        aliases = {
            "downloads": home / "Downloads",
            "download": home / "Downloads",
            "documents": home / "Documents",
            "docs": home / "Documents",
            "desktop": home / "Desktop",
            "pictures": home / "Pictures",
            "photos": home / "Pictures",
            "videos": home / "Videos",
            "music": home / "Music",
            "screenshots": home / "Pictures" / "Screenshots",
            "onedrive": home / "OneDrive",
            "home": home,
            "aaki": ROOT_DIR,
            "scratch": home / ".gemini" / "antigravity" / "scratch",
        }
        raw = folder.strip()
        key = raw.lower()
        if key in aliases:
            return aliases[key]
        # Match natural drive references: "d drive", "d:", "d", "local disk d", "drive d", "d:\"
        m = re.fullmatch(r"(?:local\s+disk\s+|drive\s+)?\(?([a-z])\)?(?:\s*drive|:|:?\\+|/)?", key)
        if m:
            drive_path = Path(f"{m.group(1).upper()}:\\")
            if drive_path.exists():
                return drive_path
        return Path(os.path.expandvars(raw)).expanduser()

    def _tool_search_files(self, query: str, folder: str = "downloads") -> dict[str, Any]:
        from difflib import SequenceMatcher

        def _norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

        def _score_name(q_norm: str, q_toks: list[str], name: str) -> float:
            n = _norm(Path(name).stem) or _norm(name)
            n_full = _norm(name)
            if not n:
                return 0.0
            if n == q_norm or n_full == q_norm:
                return 1.0
            if q_norm in n_full:
                return 0.88 + 0.08 * (len(q_norm) / max(1, len(n_full)))
            if q_toks and all(tok in n_full for tok in q_toks):
                return 0.80
            if q_toks:
                hits = sum(1 for tok in q_toks if tok in n_full)
                if hits > 0 and hits >= max(1, len(q_toks) - 1) and len(q_toks) > 1:
                    return 0.68 * (hits / len(q_toks))
            return SequenceMatcher(None, q_norm, n).ratio()

        def _scan_root(base: Path, q_norm: str, q_toks: list[str], limit_depth: int = 3) -> list[tuple[float, Path]]:
            found: list[tuple[float, Path]] = []
            if not base.exists():
                return found
            base_depth = len(base.parts)
            for root, dirs, files in os.walk(base):
                cur = Path(root)
                depth = len(cur.parts) - base_depth
                # Skip noisy/huge dirs
                dirs[:] = [d for d in dirs if d.lower() not in (".git", "node_modules", ".venv", "__pycache__", "$recycle.bin", "system volume information")]
                if depth >= limit_depth:
                    dirs[:] = []
                for entry in dirs + files:
                    sc = _score_name(q_norm, q_toks, entry)
                    if sc >= 0.58:
                        found.append((sc, cur / entry))
                if len(found) >= 60:
                    break
            return found

        q_norm = _norm(query)
        if not q_norm:
            return {"ok": False, "error": "Empty search query."}
        q_toks = [t for t in q_norm.split() if len(t) > 1] or q_norm.split()

        base = self._resolve_folder(folder)
        raw_hits = _scan_root(base, q_norm, q_toks) if base.exists() else []
        searched_roots = [str(base)]

        # If nothing matched inside the requested folder, widen across common user folders.
        if not raw_hits:
            fallbacks = [
                self._resolve_folder("downloads"),
                self._resolve_folder("desktop"),
                self._resolve_folder("documents"),
                self._resolve_folder("pictures"),
                self._resolve_folder("videos"),
                ROOT_DIR,
            ]
            seen = {str(base).lower()}
            for fb in fallbacks:
                if str(fb).lower() in seen or not fb.exists():
                    continue
                seen.add(str(fb).lower())
                searched_roots.append(str(fb))
                raw_hits.extend(_scan_root(fb, q_norm, q_toks, limit_depth=2))

        raw_hits.sort(key=lambda item: (-item[0], item[1].name.lower()))
        matches: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for sc, p in raw_hits:
            sp = str(p)
            if sp.lower() in seen_paths:
                continue
            seen_paths.add(sp.lower())
            item: dict[str, Any] = {
                "name": p.name,
                "path": sp,
                "type": "folder" if p.is_dir() else "file",
                "score": round(sc, 2),
            }
            try:
                item["modified"] = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            matches.append(item)
            if len(matches) >= 12:
                break
        return {"ok": True, "searched": searched_roots, "matches": matches}

    def _tool_set_reminder(self, text: str, due_iso: str, repeat: str = "", priority: str = "normal") -> dict[str, Any]:
        if not self.reminders:
            return {"ok": False, "error": "Reminder manager unavailable."}
        item = self.reminders.add(text, due_iso, repeat=repeat, priority=priority)
        return {"ok": True, "reminder": item}

    def _tool_list_reminders(self, query: str = "") -> dict[str, Any]:
        if not self.reminders:
            return {"ok": True, "reminders": []}
        return {"ok": True, "reminders": self.reminders.list_all(query=query)}

    def _tool_delete_reminder(self, query: str) -> dict[str, Any]:
        if not self.reminders:
            return {"ok": False, "error": "Reminder manager unavailable."}
        removed = self.reminders.delete(query)
        return {"ok": True, "removed": removed}

    def _tool_check_inbox(self, limit: int = 5, unread_only: bool = True, query: str = "") -> dict[str, Any]:
        if query and query.strip():
            return gmail_tool.search_emails(query=query, limit=limit)
        return gmail_tool.check_inbox(limit=limit, unread_only=unread_only)

    def _contacts_path(self) -> Path:
        return ROOT_DIR / "contacts.json"

    def _load_contacts(self) -> dict[str, str]:
        p = self._contacts_path()
        if not p.exists():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_contacts(self, contacts: dict[str, str]) -> None:
        self._contacts_path().write_text(json.dumps(contacts, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _hinglish_key(text: str) -> str:
        """Normalize common Hinglish/Indian-English spelling variants to a phonetic skeleton."""
        import re

        s = (text or "").lower().strip()
        # Drop trailing parenthetical label like "(Mobile)" / "(Work)" for primary matching
        s = re.sub(r"\([^)]*\)", " ", s)
        s = re.sub(r"[^a-z0-9\s]", " ", s)
        for src, dst in (
            ("ph", "f"), ("bh", "b"), ("dh", "d"), ("gh", "g"),
            ("kh", "k"), ("th", "t"), ("jh", "j"), ("sh", "s"),
            ("ch", "c"), ("zh", "z"), ("ee", "i"), ("ea", "i"),
            ("oo", "u"), ("ou", "u"), ("aa", "a"), ("ai", "e"),
            ("ay", "e"), ("au", "o"), ("ow", "o"), ("iy", "i"),
            ("v", "w"), ("z", "j"), ("q", "k"), ("x", "ks"),
        ):
            s = s.replace(src, dst)
        # Collapse repeated characters ("chhotu" -> "chotu", "kannu" -> "kanu")
        s = re.sub(r"(.)\1+", r"\1", s)
        return re.sub(r"\s+", " ", s).strip()

    def _match_contacts(self, query: str) -> list[tuple[float, str, str]]:
        """Rank contacts using exact, token, Hinglish-phonetic, and fuzzy matching."""
        import difflib

        raw_q = (query or "").strip().lower()
        phon_q = self._hinglish_key(raw_q)
        if not raw_q:
            return []
        contacts = self._load_contacts()
        scored: list[tuple[float, str, str]] = []
        for name, num in contacts.items():
            nl = name.lower().strip()
            pn = self._hinglish_key(name)
            if nl == raw_q:
                score = 1.00
            elif phon_q and pn == phon_q:
                score = 0.96
            elif raw_q in nl.split():
                score = 0.93
            elif phon_q and phon_q in pn.split():
                score = 0.90
            elif raw_q in nl:
                score = 0.84
            elif phon_q and len(phon_q) >= 3 and phon_q in pn:
                score = 0.80
            else:
                s_raw = difflib.SequenceMatcher(None, raw_q, nl).ratio()
                s_phon = difflib.SequenceMatcher(None, phon_q, pn).ratio() if phon_q and pn else 0.0
                # Also compare query against each individual token ("first name" / "nickname")
                tok_best = 0.0
                for tok in pn.split():
                    r_tok = difflib.SequenceMatcher(None, phon_q, tok).ratio() if phon_q else 0.0
                    if r_tok > tok_best:
                        tok_best = r_tok
                score = max(s_raw, s_phon, tok_best * 0.96)
            if score >= 0.56:
                scored.append((score, name, num))
        scored.sort(key=lambda x: (-x[0], len(x[1]), x[1].lower()))
        return scored

    def _resolve_contact(self, contact_or_num: str) -> dict[str, Any]:
        """Resolve a phone number OR Hinglish contact name safely without guessing wrong."""
        raw = (contact_or_num or "").strip()
        if not raw:
            return {"ok": False, "error": "Provide a contact name or phone number."}
        # Direct phone number check first
        cleaned = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
        digits = "".join(ch for ch in cleaned if ch.isdigit())
        if len(digits) >= 7 and len(digits) >= len([c for c in raw if c.isalpha()]):
            return {"ok": True, "number": cleaned, "name": raw}

        ranked = self._match_contacts(raw)
        if not ranked:
            return {"ok": False, "error": f"No contact matching '{raw}'."}
        top_score, top_name, top_num = ranked[0]
        # Ambiguity guard: if 2+ contacts tie closely, let AAKI ask instead of dialing the wrong one!
        close = [
            {"name": n, "number": num, "score": round(sc, 2)}
            for sc, n, num in ranked[:5]
            if sc >= 0.70 and (top_score - sc) <= 0.07
        ]
        if len(close) > 1 and top_score < 0.99:
            return {
                "ok": False,
                "ambiguous": True,
                "candidates": close,
                "note": "Multiple close matches found; ask the user which one they mean.",
            }
        if top_score < 0.68:
            return {
                "ok": False,
                "suggestions": [{"name": n, "number": num, "score": round(sc, 2)} for sc, n, num in ranked[:5]],
                "note": "No confident match; read these close suggestions and ask the user to confirm.",
            }
        return {"ok": True, "number": top_num, "name": top_name, "score": round(top_score, 2)}

    def _tool_phone_action(self, action: str, contact: str = "", number: str = "", message: str = "") -> dict[str, Any]:
        from urllib.parse import quote

        act = action.strip().lower()
        if act in ("open", "launch", "show"):
            os.startfile("ms-phone:")
            return {"ok": True, "opened": "Phone Link"}
        if act in ("search", "find", "lookup"):
            matches = self._match_contacts(contact or number)[:8]
            return {"ok": True, "matches": [{"name": n, "number": num, "score": round(sc, 2)} for sc, n, num in matches]}
        if act in ("list_contacts", "list", "contacts"):
            return {"ok": True, "contacts": self._load_contacts()}
        if act in ("save_contact", "save", "add_contact", "add"):
            name = contact.strip()
            cleaned = "".join(ch for ch in (number or "").strip() if ch.isdigit() or ch == "+")
            if not name or len("".join(c for c in cleaned if c.isdigit())) < 7:
                return {"ok": False, "error": "Provide contact name and valid phone number."}
            contacts = self._load_contacts()
            contacts[name] = cleaned
            self._save_contacts(contacts)
            return {"ok": True, "saved": {name: cleaned}}
        if act in ("delete_contact", "delete", "remove_contact", "remove"):
            target = contact.strip().lower()
            contacts = self._load_contacts()
            match = next((k for k in contacts if k.lower() == target or target in k.lower()), None)
            if not match:
                return {"ok": False, "error": f"No saved contact matching '{contact}'."}
            del contacts[match]
            self._save_contacts(contacts)
            return {"ok": True, "deleted": match}
        if act in ("call", "dial"):
            res = self._resolve_contact(number or contact)
            if not res.get("ok"):
                return res
            os.startfile(f"tel:{res['number']}")
            return {"ok": True, "action": "call", "contact": res["name"], "number": res["number"]}
        if act in ("sms", "text", "message"):
            res = self._resolve_contact(number or contact)
            if not res.get("ok"):
                return res
            uri = f"sms:{res['number']}"
            if message and message.strip():
                uri += f"?body={quote(message.strip())}"
            os.startfile(uri)
            return {"ok": True, "action": "sms_prefilled", "contact": res["name"], "number": res["number"], "note": "Pre-filled in Phone Link; user presses Send."}
        return {"ok": False, "error": f"Unknown phone_action: {action}"}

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

    def _tool_paste_text(
        self,
        text: str,
        replace_all: bool = False,
        press_enter: bool = False,
        restore_clipboard: bool = True,
    ) -> dict[str, Any]:
        restored = _paste_preserving_clipboard(
            text,
            replace_all=replace_all,
            press_enter=press_enter,
            restore_clipboard=restore_clipboard,
        )
        return {
            "ok": True,
            "typed_chars": len(text),
            "replaced": bool(replace_all),
            "pressed_enter": bool(press_enter),
            "clipboard_restored": restored,
        }

    def _tool_search_youtube(self, query: str) -> dict[str, Any]:
        from urllib.parse import quote_plus

        url = f"https://www.youtube.com/results?search_query={quote_plus(query.strip())}"
        webbrowser.open(url)
        return {"ok": True, "url": url}

    def _tool_snap_window(self, position: str, title: str = "") -> dict[str, Any]:
        pos = position.strip().lower()
        if pos in ("show_desktop", "minimize_all"):
            return self._tool_minimize_all()
        if pos in ("list", "running", "apps"):
            wins = [t for _, t in self._list_app_windows()]
            return {"ok": True, "count": len(wins), "windows": wins[:20]}
        if pos in ("last", "previous", "prev", "back", "alt_tab", "alttab"):
            wins = self._list_app_windows()
            if not wins:
                return {"ok": False, "error": "No running app windows found."}
            fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            target = next(((h, t) for h, t in wins if h != fg), None)
            if target is None:
                return {"ok": False, "error": "No previous app window to switch to."}
            file_ops._force_foreground(target[0])
            return {"ok": True, "window": target[1], "action": "last"}
        if not title:
            return {"ok": False, "error": "Provide a window title."}
        if pos == "focus":
            return self._tool_switch_window(title)
        hwnd, full_title = self._find_window_hwnd(title)
        if not hwnd:
            return {"ok": False, "error": f"No visible window matching: {title}"}
        user32 = ctypes.windll.user32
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

    def _tool_start_dictation(self, press_enter: bool = False) -> dict[str, Any]:
        if self.on_start_dictation:
            self.on_start_dictation(bool(press_enter))
            return {"ok": True, "mode": "dictation", "press_enter": bool(press_enter), "note": "Switching to dictation mode now; will chime and return to live chat once done."}
        return {"ok": False, "error": "Dictation engine unavailable."}

    def _tool_clipboard_write(
        self,
        text: str = "",
        target: str = "",
        action: str = "",
        count: int = 1,
        auto_paste: bool = False,
        replace_all: bool = False,
        press_enter: bool = False,
        restore_clipboard: bool = True,
    ) -> dict[str, Any]:
        act = (action or "").strip().lower().replace("-", "_").replace(" ", "_")
        tgt = (target or "").strip()

        # Pure send/submit without a new target can click the cached send button if one was just seen.
        if act in ("send", "submit", "enter", "press_enter") and not tgt and not text:
            return edit_active_text("send", click_send_button=True)

        located: dict[str, Any] | None = None
        if tgt:
            located = locate_text_box(tgt)
            if not located.get("ok"):
                return located
            if act in ("send", "submit") and not text and located.get("send_coords"):
                sx, sy = located["send_coords"]
                click_screen(sx, sy)
                return {
                    "ok": True,
                    "action": "send",
                    "method": "click",
                    "target": located.get("label", tgt),
                    "send_label": located.get("send_label", "Send"),
                }
            click_screen(located["x"], located["y"])

        # Handle edit/delete actions (clear, undo, delete_word, backspace, select_all, send)
        if act and not text:
            res = edit_active_text(
                act,
                count=count,
                click_send_button=bool(act in ("send", "submit") and located and located.get("send_coords")),
            )
            if located:
                res["target"] = located.get("label", tgt)
            return res

        # If both clear + text are requested, replace_all does both cleanly in one paste.
        if act in ("clear", "delete_all", "erase", "erase_all", "replace", "replace_all"):
            replace_all = True

        should_paste = bool(tgt or auto_paste or replace_all or press_enter)
        if should_paste:
            res = self._tool_paste_text(
                text,
                replace_all=replace_all,
                press_enter=press_enter,
                restore_clipboard=restore_clipboard,
            )
            if located:
                res["target"] = located.get("label", tgt)
                if located.get("has_send_button") and not press_enter:
                    send_label = located.get("send_label") or "Send"
                    res["has_send_button"] = True
                    res["send_label"] = send_label
                    res["note"] = (
                        f"Pasted into '{res['target']}'. A '{send_label}' option is visible — "
                        "ask the user briefly if they want to send it."
                    )
            return res

        return self._tool_set_clipboard(text)

    def _tool_profile(self, action: str, key: str = "", value: str = "") -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act in ("set", "add", "update", "save"):
            return profile_vault.set_profile_field(key, value)
        if act in ("delete", "remove", "clear"):
            return profile_vault.delete_profile_field(key)
        if act in ("get", "read"):
            flat = profile_vault.flat_profile()
            k = (key or "").strip()
            if k:
                if k in flat:
                    return {"ok": True, "key": k, "value": flat[k]}
                return {"ok": False, "error": f"Profile field '{k}' is empty or not set."}
            return {"ok": True, "profile": flat}
        if act in ("summary", "list", "status"):
            return {"ok": True, **profile_vault.profile_summary()}
        return {"ok": False, "error": f"Unknown profile action: {action}"}

    def _tool_fill_form(self, mode: str = "fill", overwrite: bool = False) -> dict[str, Any]:
        return form_bridge.fill_active_form(mode=mode, overwrite=overwrite)

    def _tool_control_timer(self, action: str) -> dict[str, Any]:
        act = action.strip().lower()
        if act == "pause":
            return self._tool_pause_timer()
        if act == "resume":
            return self._tool_resume_timer()
        if act in ("cancel", "stop", "off", "clear"):
            return self._tool_cancel_timer()
        if act == "status":
            return self._tool_get_timer_status()
        return {"ok": False, "error": f"Unknown timer action: {action}"}

    def _tool_memory(self, action: str, text: str) -> dict[str, Any]:
        act = action.strip().lower()
        if act in ("add", "remember", "save"):
            return self._tool_remember(text)
        if act in ("remove", "forget", "delete"):
            return self._tool_forget(text)
        return {"ok": False, "error": f"Unknown memory action: {action}"}

    def _tool_reminder(
        self,
        action: str,
        text: str = "",
        due_iso: str = "",
        query: str = "",
        repeat: str = "",
        priority: str = "",
        minutes: int = 10,
    ) -> dict[str, Any]:
        if not self.reminders:
            return {"ok": False, "error": "Reminder manager unavailable."}
        act = action.strip().lower()
        if act in ("set", "add", "create"):
            return self._tool_set_reminder(text, due_iso, repeat=repeat, priority=priority or "normal")
        if act in ("list", "show", "get"):
            return self._tool_list_reminders(query=query or text)
        if act in ("update", "edit", "reschedule", "modify"):
            updated = self.reminders.update(query or text, text=text if query else "", due_iso=due_iso, repeat=repeat or None, priority=priority)
            if not updated:
                return {"ok": False, "error": f"No active reminder matched '{query or text}'."}
            return {"ok": True, "reminder": updated}
        if act in ("snooze", "delay", "postpone"):
            snoozed = self.reminders.snooze(query=query or text, minutes=minutes)
            if not snoozed:
                return {"ok": False, "error": "No matching or recently fired reminder to snooze."}
            return {"ok": True, "reminder": snoozed}
        if act in ("complete", "done", "finish", "check"):
            done = self.reminders.complete(query or text)
            if not done:
                return {"ok": False, "error": f"No active reminder matched '{query or text}'."}
            return {"ok": True, "reminder": done}
        if act in ("delete", "remove", "cancel", "clear"):
            return self._tool_delete_reminder(query or text)
        return {"ok": False, "error": f"Unknown reminder action: {action}"}

    def _tool_vision_mode(self, enabled: bool) -> dict[str, Any]:
        return self._tool_enter_vision_mode() if enabled else self._tool_exit_vision_mode()

    def _tool_orb_visibility(self, mode: str) -> dict[str, Any]:
        m = mode.strip().lower()
        if m in ("pin", "stay", "show"):
            return self._tool_stay_on_screen()
        if m in ("hide", "disappear", "vanish", "auto"):
            return self._tool_allow_auto_hide()
        if m in ("ghost", "click_through", "clickthrough", "passthrough", "pass_through"):
            if self.on_ghost_change:
                self.on_ghost_change(True)
            return {"ok": True, "ghost_mode": True, "note": "Clicks now pass through the orb. Turn off from voice or the system tray icon."}
        if m in ("solid", "interactive", "unghost", "normal"):
            if self.on_ghost_change:
                self.on_ghost_change(False)
            return {"ok": True, "ghost_mode": False, "note": "Orb is interactive again."}
        return {"ok": False, "error": f"Unknown visibility mode: {mode}"}

    def _tool_preview_state(self, state: str, seconds: float = 10.0) -> dict[str, Any]:
        valid = {"idle", "connecting", "listening", "thinking", "speaking", "muted", "error", "vision", "timer", "dictation", "appear", "disappear", "dissolve"}
        st = state.strip().lower()
        if st not in valid:
            return {"ok": False, "error": f"Unknown state '{state}'. Choose from: {', '.join(sorted(valid))}"}
        dur = max(1.0, min(30.0, float(seconds)))
        if self.on_preview_state:
            self.on_preview_state(st, dur)
        return {"ok": True, "previewing": st, "seconds": dur}

    def _tool_power_action(self, action: str) -> dict[str, Any]:
        act = action.strip().lower()
        if act == "lock":
            return self._tool_lock_pc()
        if act == "sleep":
            return self._tool_sleep_pc()
        return {"ok": False, "error": f"Unknown power action: {action}"}

    def _tool_open_path(self, target: str, in_vscode: bool = False) -> dict[str, Any]:
        if in_vscode:
            return self._tool_open_project(target)
        path = self._resolve_folder(target)
        if not path.exists():
            path = self._resolve_project(target)
        if not path.exists():
            # Fuzzy fallback across user folders (catches misspoken/spaced names, files & folders).
            search_res = self._tool_search_files(target, folder="downloads")
            hits = search_res.get("matches") or []
            if hits and float(hits[0].get("score", 0.0)) >= 0.72:
                path = Path(hits[0]["path"])
            elif hits:
                return {
                    "ok": False,
                    "error": f"No exact match for '{target}', did you mean one of these?",
                    "suggestions": [h["path"] for h in hits[:5]],
                }
            else:
                return {"ok": False, "error": f"Path not found: {target}"}
        if path.is_dir():
            file_ops.open_folder_in_focus(path)
        else:
            os.startfile(str(path))
        return {"ok": True, "path": str(path), "focused": True}

    def _tool_file_action(
        self,
        action: str,
        folder: str = "",
        destination: str = "",
        query: str = "",
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()
        src_folder = self._resolve_folder(folder) if folder.strip() else (file_ops.get_last_folder() or self._resolve_folder("downloads"))

        if act in ("latest", "last", "recent", "newest"):
            item = file_ops.latest_entry(src_folder, query=query)
            if not item:
                return {"ok": False, "error": f"No matching entries found in {src_folder}."}
            return {"ok": True, "folder": str(src_folder), "entry": file_ops.entry_info(item)}

        if act in ("copy", "cut"):
            item = file_ops.latest_entry(src_folder, query=query)
            if not item:
                return {"ok": False, "error": f"No matching entries found in {src_folder}."}
            is_cut = act == "cut"
            file_ops.set_clipboard_files([item], cut=is_cut)
            return {
                "ok": True,
                "action": "cut" if is_cut else "copied_to_clipboard",
                "entry": file_ops.entry_info(item),
                "note": "Ready to paste with Ctrl+V or by asking me to paste/move it to a folder.",
            }

        if act in ("paste", "move"):
            if not destination.strip():
                return {"ok": False, "error": "Specify a destination folder to paste/move into."}
            dest_dir = self._resolve_folder(destination)
            if not dest_dir.exists():
                cand_proj = self._resolve_project(destination)
                if cand_proj.exists():
                    dest_dir = cand_proj
            # Prefer remembered copied/cut selection if user didn't pass a new folder/query.
            last_path, last_mode = file_ops.get_last_selection()
            if not folder.strip() and not query.strip() and last_path is not None:
                src = last_path
                should_move = (act == "move") or (last_mode == "cut")
            else:
                src_item = file_ops.latest_entry(src_folder, query=query)
                if not src_item:
                    return {"ok": False, "error": f"No matching entries found in {src_folder}."}
                src = src_item
                should_move = act == "move" or (last_path == src and last_mode == "cut")
            return file_ops.copy_or_move_entry(src, dest_dir, move=should_move)

        return {"ok": False, "error": f"Unknown file_action: {action}"}

    def _tool_browser_tab(self, action: str = "last", query: str = "") -> dict[str, Any]:
        act = (action or "last").strip().lower()
        if act in ("list", "show", "tabs"):
            return form_bridge.list_browser_tabs()
        if act in ("last", "previous", "prev", "back"):
            return form_bridge.switch_browser_tab("last")
        if act in ("switch", "open", "focus", "goto"):
            return form_bridge.switch_browser_tab(query or "last")
        return {"ok": False, "error": f"Unknown browser_tab action: {action}"}

    def _tool_do_not_disturb(self, action: str = "status") -> dict[str, Any]:
        from ctypes import wintypes

        class _WNF(ctypes.Structure):
            _fields_ = [("Data", wintypes.ULONG * 2)]

        ntdll = ctypes.windll.ntdll
        sn = _WNF((0xA3BF1C75, 0x0D83063E))  # WNF_SHEL_QUIETHOURS_ACTIVE_PROFILE_CHANGED

        def _read_dnd() -> int:
            stamp = wintypes.ULONG(0)
            buf = ctypes.create_string_buffer(16)
            size = wintypes.ULONG(16)
            hr = ntdll.NtQueryWnfStateData(ctypes.byref(sn), None, None, ctypes.byref(stamp), buf, ctypes.byref(size))
            if hr != 0:
                raise OSError(f"NtQueryWnfStateData failed: {hex(hr & 0xFFFFFFFF)}")
            return int.from_bytes(buf.raw[:4], "little")

        def _write_dnd(val: int) -> None:
            data = ctypes.c_uint32(val)
            hr = ntdll.NtUpdateWnfStateData(
                ctypes.byref(sn), ctypes.byref(data), ctypes.sizeof(data), None, None, 0, 0
            )
            if hr != 0:
                raise OSError(f"NtUpdateWnfStateData failed: {hex(hr & 0xFFFFFFFF)}")

        cur = _read_dnd()
        act = (action or "status").strip().lower()
        if act in ("status", "check", "get"):
            return {"ok": True, "enabled": cur != 0, "profile": cur}
        if act in ("on", "enable", "start"):
            _write_dnd(1)
            return {"ok": True, "enabled": True}
        if act in ("off", "disable", "stop"):
            _write_dnd(0)
            return {"ok": True, "enabled": False}
        if act == "toggle":
            nxt = 0 if cur != 0 else 1
            _write_dnd(nxt)
            return {"ok": True, "enabled": nxt != 0}
        return {"ok": False, "error": f"Unknown do_not_disturb action: {action}"}

    def _tool_clipboard_history(
        self,
        action: str = "list",
        index: int = 1,
        limit: int = 5,
        kind: str = "",
        source: str = "",
        query: str = "",
    ) -> dict[str, Any]:
        if self.clip_history is None:
            return {"ok": False, "error": "Clipboard history watcher is unavailable."}
        act = (action or "list").strip().lower()
        if act in ("list", "show", "recent", "history"):
            items = self.clip_history.list_items(limit=limit, kind=kind, source=source, query=query)
            return {"ok": True, "count": len(items), "items": items}
        if act == "clear":
            removed = self.clip_history.clear()
            return {"ok": True, "cleared": removed}
        if act in ("copy", "paste"):
            item = self.clip_history.get_item(index=index, kind=kind, source=source, query=query)
            if not item:
                return {"ok": False, "error": "No matching clipboard history entry found."}
            txt = str(item["text"])
            if act == "copy":
                self.clip_history.ignore_once(txt)
                pyperclip.copy(txt)
                return {
                    "ok": True,
                    "action": "copied",
                    "kind": item.get("kind"),
                    "source_app": item.get("source_app"),
                    "preview": " ".join(txt.split())[:90],
                }
            from aaki.text_transform import paste_text_safely

            paste_text_safely(txt, clip_history=self.clip_history, restore_clipboard=True)
            return {
                "ok": True,
                "action": "pasted",
                "kind": item.get("kind"),
                "source_app": item.get("source_app"),
                "preview": " ".join(txt.split())[:90],
            }
        return {"ok": False, "error": f"Unknown clipboard_history action: {action}"}

    def _tool_text_transform(
        self,
        action: str = "rewrite",
        instruction: str = "",
        output_mode: str = "replace",
    ) -> dict[str, Any]:
        from aaki.text_transform import transform_text

        return transform_text(
            action=action,
            instruction=instruction,
            output_mode=output_mode,
            clip_history=self.clip_history,
        )
