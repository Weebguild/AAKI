"""Windows file-concierge operations for AAKI (CF_HDROP copy/cut, paste/move, Explorer focus).

Uses pywin32 (already installed) so copied/cut files work natively with manual Ctrl+V
in File Explorer, Discord, WhatsApp, and Gmail, as well as direct voice paste/move.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import struct
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("aaki.file_ops")

_TEMP_SUFFIXES = (".crdownload", ".part", ".tmp", ".opdownload")
_IGNORED_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}

_LOCK = threading.Lock()
_LAST_PATH: Path | None = None
_LAST_MODE: str = "copy"  # "copy" or "cut"
_LAST_FOLDER: Path | None = None


def set_last_folder(folder: Path) -> None:
    global _LAST_FOLDER
    with _LOCK:
        _LAST_FOLDER = folder


def get_last_folder() -> Path | None:
    with _LOCK:
        return _LAST_FOLDER


def get_last_selection() -> tuple[Path | None, str]:
    with _LOCK:
        return _LAST_PATH, _LAST_MODE


def set_last_selection(path: Path | None, mode: str = "copy") -> None:
    global _LAST_PATH, _LAST_MODE
    with _LOCK:
        _LAST_PATH = path
        _LAST_MODE = "cut" if mode == "cut" else "copy"


def _force_foreground(hwnd: int) -> None:
    """Bring a window cleanly to the front on Windows 11 (bypasses taskbar flash block)."""
    user32 = ctypes.windll.user32
    SW_RESTORE = 9
    VK_MENU = 0x12
    KEYEVENTF_KEYUP = 0x0002
    try:
        user32.ShowWindow(hwnd, SW_RESTORE)
        # Brief synthetic Alt tap unlocks SetForegroundWindow when called from a background process.
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    except Exception:
        pass


def open_folder_in_focus(path: Path) -> bool:
    """Open a folder or drive root in File Explorer and force it to the foreground."""
    if not path.exists():
        return False
    # Drive roots like Path("D:\\") have path.name == "" — matching "" in title
    # previously matched ANY open Explorer window (e.g. C:\)!
    is_drive_root = bool(path.drive) and path.resolve() == Path(path.drive + "\\").resolve()
    drive_tag = f"({path.drive.lower()})" if is_drive_root else ""
    target_name = "" if is_drive_root else path.name.strip().lower()
    user32 = ctypes.windll.user32

    def _find_explorer() -> int:
        found = 0

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd: int, _lp: int) -> bool:
            nonlocal found
            if not user32.IsWindowVisible(hwnd):
                return True
            cls_buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls_buf, 64)
            if cls_buf.value != "CabinetWClass":
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            tbuf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, tbuf, length + 1)
            title = tbuf.value.strip().lower()
            if is_drive_root:
                if drive_tag in title or title == path.drive.lower() or title == f"{path.drive.lower()}\\":
                    found = int(hwnd)
                    return False
            elif target_name and (title == target_name or target_name in title):
                found = int(hwnd)
                return False
            return True

        user32.EnumWindows(enum_cb, 0)
        return found

    existing = _find_explorer()
    if existing:
        _force_foreground(existing)
        set_last_folder(path)
        return True

    os.startfile(str(path))
    set_last_folder(path)

    # Poll briefly for the new Explorer window to appear and focus it.
    deadline = time.monotonic() + 1.8
    while time.monotonic() < deadline:
        hwnd = _find_explorer()
        if hwnd:
            _force_foreground(hwnd)
            return True
        time.sleep(0.08)
    return True


def latest_entry(folder: Path, query: str = "") -> Path | None:
    """Return the most recently created/modified non-temp file or folder in `folder`."""
    if not folder.exists() or not folder.is_dir():
        return None
    needle = (query or "").strip().lower()
    best: tuple[float, Path] | None = None
    for item in folder.iterdir():
        low = item.name.lower()
        if low in _IGNORED_NAMES or low.endswith(_TEMP_SUFFIXES):
            continue
        if needle and needle not in low:
            continue
        try:
            st = item.stat()
            stamp = max(st.st_mtime, st.st_ctime)
        except Exception:
            continue
        if best is None or stamp > best[0]:
            best = (stamp, item)
    return best[1] if best else None


def entry_info(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
        return {
            "name": path.name,
            "path": str(path),
            "is_dir": path.is_dir(),
            "size_kb": round(st.st_size / 1024.0, 1) if path.is_file() else None,
            "modified": datetime.fromtimestamp(max(st.st_mtime, st.st_ctime)).strftime("%Y-%m-%d %H:%M"),
        }
    except Exception:
        return {"name": path.name, "path": str(path), "is_dir": path.is_dir()}


def set_clipboard_files(paths: list[Path], cut: bool = False) -> bool:
    """Place real Windows CF_HDROP file list (+ Copy/Cut DropEffect) onto the clipboard."""
    import win32clipboard

    if not paths:
        return False
    # DROPFILES struct (20 bytes): pFiles=20, pt=(0,0), fNC=0, fWide=1 (UTF-16LE)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    file_list = ("\0".join(str(p.resolve()) for p in paths) + "\0\0").encode("utf-16le")
    drop_bytes = header + file_list

    # DROPEFFECT_MOVE = 2, DROPEFFECT_COPY = 1 | DROPEFFECT_LINK = 5
    drop_effect = struct.pack("<I", 2 if cut else 5)
    fmt_effect = win32clipboard.RegisterClipboardFormat("Preferred DropEffect")

    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32clipboard.CF_HDROP, drop_bytes)
        win32clipboard.SetClipboardData(fmt_effect, drop_effect)
    finally:
        win32clipboard.CloseClipboard()
    set_last_selection(paths[0], mode="cut" if cut else "copy")
    return True


def _unique_dest(dest_dir: Path, name: str) -> Path:
    cand = dest_dir / name
    if not cand.exists():
        return cand
    p = Path(name)
    stem, suffix = p.stem, p.suffix
    i = 2
    while True:
        alt = dest_dir / f"{stem} ({i}){suffix}"
        if not alt.exists():
            return alt
        i += 1


def copy_or_move_entry(src: Path, dest_dir: Path, move: bool = False) -> dict[str, Any]:
    """Safely copy or move a file or folder into `dest_dir` without overwriting collisions."""
    if not src.exists():
        return {"ok": False, "error": f"Source no longer exists: {src}"}
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = _unique_dest(dest_dir, src.name)
    if move:
        shutil.move(str(src), str(target))
        set_last_selection(target, mode="copy")
        return {"ok": True, "action": "moved", "name": target.name, "from": str(src), "to": str(target)}
    if src.is_dir():
        shutil.copytree(str(src), str(target))
    else:
        shutil.copy2(str(src), str(target))
    set_last_selection(target, mode="copy")
    return {"ok": True, "action": "copied", "name": target.name, "from": str(src), "to": str(target)}
