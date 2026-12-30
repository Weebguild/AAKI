"""Zero-dependency Echo Dot-style per-app audio ducker using Windows WASAPI.

While AAKI is actively listening, speaking, or dictating, lowers every *other*
app's audio session volume to a subtle fraction (default 22%) — leaving AAKI's
own process untouched at 100%. Restores every app's exact original volume the
moment AAKI goes idle (plus an atexit safety net so apps are never left quiet).
"""

from __future__ import annotations

import atexit
import ctypes
import json
import logging
import os
import sys
import threading
import uuid
from ctypes import POINTER, byref, c_float, c_int, c_long, c_ulong, c_void_p, cast, wintypes
from pathlib import Path

log = logging.getLogger("aaki.duck")

_STATE_PATH = Path(__file__).resolve().parent.parent / ".duck_state.json"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _g(s: str) -> _GUID:
    u = uuid.UUID(s)
    return _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


_CLSID_MMDeviceEnumerator = _g("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _g("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_IAudioSessionManager2 = _g("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
_IID_IAudioSessionControl2 = _g("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")
_IID_ISimpleAudioVolume = _g("87CE5498-68D6-44E5-9215-6DA47EF883D8")


def _release(ptr: c_void_p) -> None:
    if ptr:
        try:
            vt = cast(ptr, POINTER(POINTER(c_void_p))).contents
            ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vt[2])(ptr)
        except Exception:
            pass


def _iter_other_app_volumes(own_pids: set[int]):
    """Yield (pid, ISimpleAudioVolume_ptr, current_volume) for non-AAKI audio sessions."""
    if sys.platform != "win32":
        return
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    ep = c_void_p()
    dev = c_void_p()
    mgr = c_void_p()
    ses_enum = c_void_p()
    try:
        if ole32.CoCreateInstance(
            byref(_CLSID_MMDeviceEnumerator), None, 23, byref(_IID_IMMDeviceEnumerator), byref(ep)
        ) != 0 or not ep:
            return
        get_def = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, c_int, POINTER(c_void_p))(
            cast(ep, POINTER(POINTER(c_void_p))).contents[4]
        )
        if get_def(ep, 0, 1, byref(dev)) != 0 or not dev:
            return
        activate = ctypes.WINFUNCTYPE(
            c_long, c_void_p, POINTER(_GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p)
        )(cast(dev, POINTER(POINTER(c_void_p))).contents[3])
        if activate(dev, byref(_IID_IAudioSessionManager2), 23, None, byref(mgr)) != 0 or not mgr:
            return
        get_enum = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_void_p))(
            cast(mgr, POINTER(POINTER(c_void_p))).contents[5]
        )
        if get_enum(mgr, byref(ses_enum)) != 0 or not ses_enum:
            return
        cnt = c_int(0)
        ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_int))(
            cast(ses_enum, POINTER(POINTER(c_void_p))).contents[3]
        )(ses_enum, byref(cnt))
        get_ses = ctypes.WINFUNCTYPE(c_long, c_void_p, c_int, POINTER(c_void_p))(
            cast(ses_enum, POINTER(POINTER(c_void_p))).contents[4]
        )
        for i in range(cnt.value):
            ctl = c_void_p()
            ctl2 = c_void_p()
            vol = c_void_p()
            try:
                if get_ses(ses_enum, i, byref(ctl)) != 0 or not ctl:
                    continue
                qi = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(_GUID), POINTER(c_void_p))(
                    cast(ctl, POINTER(POINTER(c_void_p))).contents[0]
                )
                pid = wintypes.DWORD(0)
                if qi(ctl, byref(_IID_IAudioSessionControl2), byref(ctl2)) == 0 and ctl2:
                    ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(wintypes.DWORD))(
                        cast(ctl2, POINTER(POINTER(c_void_p))).contents[14]
                    )(ctl2, byref(pid))
                if pid.value in own_pids or pid.value == 0:
                    continue
                if qi(ctl, byref(_IID_ISimpleAudioVolume), byref(vol)) != 0 or not vol:
                    continue
                cur = c_float(1.0)
                get_mv = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(c_float))(
                    cast(vol, POINTER(POINTER(c_void_p))).contents[4]
                )
                if get_mv(vol, byref(cur)) != 0:
                    continue
                yield int(pid.value), vol, float(cur.value)
            finally:
                _release(vol)
                _release(ctl2)
                _release(ctl)
    finally:
        _release(ses_enum)
        _release(mgr)
        _release(dev)
        _release(ep)


def _set_master_volume(vol_ptr: c_void_p, level: float) -> None:
    lvl = max(0.0, min(1.0, float(level)))
    ctypes.WINFUNCTYPE(c_long, c_void_p, c_float, c_void_p)(
        cast(vol_ptr, POINTER(POINTER(c_void_p))).contents[3]
    )(vol_ptr, c_float(lvl), None)


class AudioDucker:
    """Reference-counted ducker: safe when Live and Dictation overlap briefly."""

    def __init__(self, enabled: bool = True, duck_level: float = 0.22, state_path: Path | None = None) -> None:
        self._enabled = bool(enabled)
        self._duck_level = max(0.05, min(0.85, float(duck_level)))
        self._state_path = Path(state_path) if state_path is not None else _STATE_PATH
        self._lock = threading.Lock()
        self._depth = 0
        self._saved: dict[int, float] = {}
        self._own_pids = {os.getpid(), os.getppid()}
        self._recover_stale_state()
        atexit.register(self.restore_all)

    def _persist_state(self, saved: dict[int, float]) -> None:
        try:
            if not saved:
                self._clear_state()
                return
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({str(k): float(v) for k, v in saved.items()}), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception as exc:
            log.warning("Failed to persist duck state: %s", exc)

    def _clear_state(self) -> None:
        try:
            if self._state_path.exists():
                self._state_path.unlink()
        except Exception as exc:
            log.warning("Failed to clear duck state: %s", exc)

    def _recover_stale_state(self) -> None:
        """Restore any sessions left ducked by a previous crash or force-kill."""
        if not self._state_path.exists():
            return
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
            saved = {int(k): float(v) for k, v in raw.items()}
        except Exception as exc:
            log.warning("Could not read stale duck state: %s", exc)
            self._clear_state()
            return
        if not saved:
            self._clear_state()
            return
        restored = 0
        try:
            for pid, vol_ptr, _ in _iter_other_app_volumes(self._own_pids):
                if pid in saved:
                    _set_master_volume(vol_ptr, saved[pid])
                    restored += 1
            if restored:
                log.info("Recovered %d stale ducked app audio session(s) on startup.", restored)
        except Exception as exc:
            log.warning("Stale audio restore failed: %s", exc)
        finally:
            self._clear_state()

    def acquire(self) -> None:
        if not self._enabled:
            return
        with self._lock:
            self._depth += 1
            if self._depth > 1:
                return
            saved: dict[int, float] = {}
            try:
                for pid, vol_ptr, cur in _iter_other_app_volumes(self._own_pids):
                    if cur <= self._duck_level + 0.01:
                        continue
                    saved.setdefault(pid, cur)
                    _set_master_volume(vol_ptr, cur * self._duck_level)
                self._saved = saved
                if saved:
                    self._persist_state(saved)
                    log.info("Ducked %d app audio session(s) to %.0f%%.", len(saved), self._duck_level * 100)
            except Exception as exc:
                log.warning("Audio duck failed: %s", exc)

    def release(self) -> None:
        if not self._enabled:
            return
        with self._lock:
            if self._depth > 0:
                self._depth -= 1
            if self._depth > 0 or not self._saved:
                return
            self._restore_locked()

    def restore_all(self) -> None:
        with self._lock:
            self._depth = 0
            if self._saved:
                self._restore_locked()

    def _restore_locked(self) -> None:
        saved = self._saved
        self._saved = {}
        restored = 0
        try:
            for pid, vol_ptr, _ in _iter_other_app_volumes(self._own_pids):
                if pid in saved:
                    _set_master_volume(vol_ptr, saved[pid])
                    restored += 1
            if restored:
                log.info("Restored %d ducked app audio session(s).", restored)
        except Exception as exc:
            log.warning("Audio restore failed: %s", exc)
        finally:
            self._clear_state()
