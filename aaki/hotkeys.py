"""Lightweight native Win32 global hotkey listener (zero polling, zero extra deps)."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from typing import Callable

user32 = ctypes.windll.user32

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
}

_KEYS = {
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(i): ord("0") + i for i in range(10)},
    **{f"f{i}": 0x70 + (i - 1) for i in range(1, 13)},
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse 'alt+shift+space' into (modifiers, virtual_key)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in _MODS:
            mods |= _MODS[p]
        elif p in _KEYS:
            vk = _KEYS[p]
        elif len(p) == 1 and p.upper() in _KEYS:
            vk = _KEYS[p.upper()]
        else:
            return None
    return (mods, vk) if vk else None


class GlobalHotkeyListener:
    """Runs Win32 RegisterHotKey on a dedicated daemon thread."""

    def __init__(self, bindings: list[tuple[str, Callable[[], None]]]) -> None:
        self._bindings = bindings
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="aaki-hotkeys")
        self._thread.start()

    def stop(self) -> None:
        if self._thread_id is not None:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    def _run(self) -> None:
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        callbacks: dict[int, Callable[[], None]] = {}
        hid = 1
        for spec, cb in self._bindings:
            parsed = parse_hotkey(spec)
            if not parsed:
                continue
            mods, vk = parsed
            if user32.RegisterHotKey(None, hid, mods, vk):
                callbacks[hid] = cb
                hid += 1

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    cb = callbacks.get(int(msg.wParam))
                    if cb:
                        cb()
        finally:
            for registered_id in callbacks:
                user32.UnregisterHotKey(None, registered_id)
