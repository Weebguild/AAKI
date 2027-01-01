"""Clipboard Time Machine for AAKI — event-driven, privacy-filtered local clipboard history.

Uses Win32 AddClipboardFormatListener on a hidden message-only window so idle CPU is 0%.
Auto-skips passwords, OTPs, API keys, credit cards, and password-manager windows.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pyperclip

from aaki.config import ROOT_DIR

log = logging.getLogger("aaki.clip_history")

_HISTORY_PATH = ROOT_DIR / ".clipboard_history.json"
_MAX_ITEMS = 50
_MAX_CHARS = 20_000

_WM_CLIPBOARDUPDATE = 0x031D
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_HWND_MESSAGE = ctypes.c_void_p(-3)

_PW_MANAGER_RE = re.compile(r"(bitwarden|1password|keepass|lastpass|dashlane|proton\s*pass)", re.I)
_OTP_RE = re.compile(r"^\d{4,8}$")
_SECRET_RE = re.compile(
    r"(gsk_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_\-]{25,}|sk-[A-Za-z0-9_\-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9\-]{15,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
)
_KV_SECRET_RE = re.compile(r"\b(password|passwd|pwd|otp|cvv|secret|api[_-]?key|access[_-]?token)\s*[:=]\s*\S+", re.I)
_URL_RE = re.compile(r"^https?://\S+$", re.I)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CODE_HINTS = ("def ", "class ", "import ", "const ", "function ", "return ", "SELECT ", "=>", "{", "}", "();", "```")


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    alt = False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def _is_sensitive(text: str, source_title: str) -> bool:
    if _PW_MANAGER_RE.search(source_title or ""):
        return True
    s = text.strip()
    if not s:
        return True
    if _OTP_RE.fullmatch(s):
        return True
    if _SECRET_RE.search(s) or _KV_SECRET_RE.search(s):
        return True
    digits_only = re.sub(r"[\s\-]", "", s)
    if _luhn_valid(digits_only):
        return True
    return False


def _classify(text: str) -> str:
    s = text.strip()
    if _URL_RE.match(s):
        return "url"
    if _EMAIL_RE.match(s):
        return "email"
    if any(h in s for h in _CODE_HINTS) and ("\n" in s or len(s) >= 24):
        return "code"
    return "text"


def _active_window_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def _short_app_name(title: str) -> str:
    if not title:
        return "Unknown"
    for sep in (" — ", " - ", " | "):
        if sep in title:
            return title.split(sep)[-1].strip()[:28]
    return title[:28]


def _relative_age(ts: float, now: float | None = None) -> str:
    secs = max(0, int((now if now is not None else time.time()) - ts))
    if secs < 60:
        return f"{secs}s ago"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def _make_preview(text: str, limit: int = 90) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


class ClipboardHistory:
    """Thread-safe local ring buffer of recent non-sensitive clipboard text items."""

    def __init__(self, path: Path = _HISTORY_PATH, max_items: int = _MAX_ITEMS) -> None:
        self._path = path
        self._max_items = int(max_items)
        self._lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._running = False
        self._ignore_next = ""
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._items = [x for x in data if isinstance(x, dict) and x.get("text")][: self._max_items]
        except Exception as exc:
            log.debug("Could not load clipboard history: %s", exc)

    def _save(self) -> None:
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._items, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception as exc:
            log.debug("Could not save clipboard history: %s", exc)

    def record(self, text: str, source_title: str = "") -> bool:
        """Validate and prepend a clipboard entry. Returns True if stored."""
        if not text or len(text) > _MAX_CHARS:
            return False
        if self._ignore_next and text == self._ignore_next:
            self._ignore_next = ""
            return False
        src_title = source_title or _active_window_title()
        if _is_sensitive(text, src_title):
            return False
        entry = {
            "text": text,
            "kind": _classify(text),
            "source_app": _short_app_name(src_title),
            "ts": round(time.time(), 1),
        }
        with self._lock:
            if self._items and self._items[0].get("text") == text:
                self._items[0]["ts"] = entry["ts"]
                self._save()
                return False
            # Remove older exact duplicate so newest bubbles to top.
            self._items = [x for x in self._items if x.get("text") != text]
            self._items.insert(0, entry)
            if len(self._items) > self._max_items:
                self._items = self._items[: self._max_items]
            self._save()
        return True

    def ignore_once(self, text: str) -> None:
        """Suppress recording a single internal clipboard restore/paste."""
        self._ignore_next = text or ""

    def list_items(
        self,
        limit: int = 5,
        kind: str = "",
        source: str = "",
        query: str = "",
    ) -> list[dict[str, Any]]:
        lim = max(1, min(20, int(limit or 5)))
        k_low = (kind or "").strip().lower()
        s_low = (source or "").strip().lower()
        q_low = (query or "").strip().lower()
        now = time.time()
        out: list[dict[str, Any]] = []
        with self._lock:
            for item in self._items:
                if k_low and item.get("kind", "") != k_low:
                    continue
                if s_low and s_low not in item.get("source_app", "").lower():
                    continue
                if q_low and q_low not in item.get("text", "").lower():
                    continue
                out.append(
                    {
                        "index": len(out) + 1,
                        "kind": item.get("kind", "text"),
                        "source_app": item.get("source_app", "Unknown"),
                        "age": _relative_age(float(item.get("ts", now)), now),
                        "preview": _make_preview(str(item.get("text", ""))),
                        "chars": len(str(item.get("text", ""))),
                    }
                )
                if len(out) >= lim:
                    break
        return out

    def get_item(
        self,
        index: int = 1,
        kind: str = "",
        source: str = "",
        query: str = "",
    ) -> dict[str, Any] | None:
        k_low = (kind or "").strip().lower()
        s_low = (source or "").strip().lower()
        q_low = (query or "").strip().lower()
        idx = max(1, int(index or 1))
        matches: list[dict[str, Any]] = []
        with self._lock:
            for item in self._items:
                if k_low and item.get("kind", "") != k_low:
                    continue
                if s_low and s_low not in item.get("source_app", "").lower():
                    continue
                if q_low and q_low not in item.get("text", "").lower():
                    continue
                matches.append(dict(item))
        if not matches or idx > len(matches):
            return None
        return matches[idx - 1]

    def clear(self) -> int:
        with self._lock:
            count = len(self._items)
            self._items.clear()
            self._save()
            return count

    def start(self) -> None:
        if sys.platform != "win32" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_listener, daemon=True, name="aaki-clip-watch")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(self._hwnd, _WM_CLOSE, 0, 0)
            except Exception:
                pass

    def _run_listener(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_CLIPBOARDUPDATE:
                try:
                    txt = pyperclip.paste()
                    if isinstance(txt, str) and txt.strip():
                        self.record(txt)
                except Exception:
                    pass
                return 0
            if msg == _WM_DESTROY:
                try:
                    user32.RemoveClipboardFormatListener(hwnd)
                except Exception:
                    pass
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        cb = WNDPROC(wnd_proc)
        cls_name = f"AAKI_ClipWatch_{os.getpid()}"

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HICON),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = cb
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, "", 0, 0, 0, 0, 0, _HWND_MESSAGE, None, hinst, None)
        if not hwnd:
            log.warning("Clipboard listener window creation failed.")
            self._running = False
            return
        self._hwnd = int(hwnd)
        user32.AddClipboardFormatListener(hwnd)
        log.info("Clipboard Time Machine active (%d saved item(s)).", len(self._items))

        msg = wintypes.MSG()
        while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._hwnd = 0
        self._running = False
