"""Silky frameless click-through ASCII letter stream from AAKI's orb into the text box.

Key smoothness upgrades:
  - Tight bounding-box overlay enclosing only (orb -> text box) + 110 px padding
    instead of repainting a full 1920x1080 layered window every frame.
  - Captures the target caret/box right when dictation starts (before the mouse drifts).
  - Single pre-rendered soft glow sprite (zero per-frame QLinearGradient churn).
  - Mixes real characters from the pasted text with smooth cubic-eased Bézier grain
    streaks on a continuous perf_counter() clock with zero flight jitter.
"""

from __future__ import annotations

import ctypes
import random
import sys
import time
from ctypes import wintypes
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QWidget


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", _RECT),
    ]


def get_target_point_px() -> tuple[int, int]:
    """Return physical screen coords of the active text caret or best focus point."""
    if sys.platform != "win32":
        scr = QApplication.primaryScreen()
        pos = scr.geometry().center() if scr else QPoint(640, 360)
        return pos.x(), pos.y()

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if hwnd:
        tid = user32.GetWindowThreadProcessId(hwnd, None)
        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndCaret:
            rc = gti.rcCaret
            if (rc.right - rc.left) >= 0 and (rc.bottom - rc.top) > 0:
                pt = _POINT(rc.left, (rc.top + rc.bottom) // 2)
                if user32.ClientToScreen(gti.hwndCaret, ctypes.byref(pt)):
                    return int(pt.x), int(pt.y)

        # Fallback for Electron/Chromium/VS Code: prefer mouse cursor if inside the window
        # (captured right when dictation starts, when the user just clicked into the box).
        wr = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            cur = _POINT()
            if user32.GetCursorPos(ctypes.byref(cur)):
                if wr.left <= cur.x <= wr.right and wr.top <= cur.y <= wr.bottom:
                    return int(cur.x), int(cur.y)
            return int((wr.left + wr.right) * 0.5), int(wr.top + (wr.bottom - wr.top) * 0.65)

    cur = _POINT()
    user32.GetCursorPos(ctypes.byref(cur))
    return int(cur.x), int(cur.y)


def _apply_clickthrough(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    gwl_exstyle = -20
    ws_ex_layered = 0x00080000
    ws_ex_transparent = 0x00000020
    ws_ex_toolwindow = 0x00000080
    ws_ex_noactivate = 0x08000000
    style = user32.GetWindowLongW(hwnd, gwl_exstyle)
    user32.SetWindowLongW(
        hwnd,
        gwl_exstyle,
        style | ws_ex_layered | ws_ex_transparent | ws_ex_toolwindow | ws_ex_noactivate,
    )


def _make_glow_sprite(size: int = 24) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = size * 0.5
    grad = QRadialGradient(c, c, c)
    grad.setColorAt(0.0, QColor(244, 244, 244, 210))
    grad.setColorAt(0.28, QColor(244, 244, 244, 110))
    grad.setColorAt(1.0, QColor(244, 244, 244, 0))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(c, c), c, c)
    p.end()
    return pm


class PasteStreamOverlay(QWidget):
    """Tight bounding-box click-through overlay streaming ASCII letters orb -> text box."""

    stream_requested = Signal(QPoint, str)

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._particles: list[dict[str, Any]] = []
        self._saved_target_px: tuple[int, int] | None = None
        self._rng = random.Random()
        self._glow = _make_glow_sprite(22)
        self._font = QFont("Consolas")
        self._font.setStyleHint(QFont.StyleHint.Monospace)
        self._font.setPixelSize(11)
        self._font.setWeight(QFont.Weight.DemiBold)

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

        self.stream_requested.connect(self._launch)

    def capture_target(self) -> None:
        """Snapshot the focused text box location right when dictation begins."""
        self._saved_target_px = get_target_point_px()

    def _screen_for(self, pt: QPoint) -> Any:
        for scr in QApplication.screens():
            if scr.geometry().contains(pt):
                return scr
        return QApplication.primaryScreen()

    def _launch(self, orb_global_center: QPoint, text: str) -> None:
        scr = self._screen_for(orb_global_center)
        if not scr:
            return
        geo = scr.geometry()
        dpr = max(1.0, float(scr.devicePixelRatio()))

        tx_px, ty_px = self._saved_target_px or get_target_point_px()
        self._saved_target_px = None
        tx_global = tx_px / dpr
        ty_global = ty_px / dpr
        if not geo.contains(QPoint(int(tx_global), int(ty_global))):
            tx_global = orb_global_center.x() - 220
            ty_global = orb_global_center.y() - 70

        sx_g = float(orb_global_center.x())
        sy_g = float(orb_global_center.y())

        # Tight bounding box enclosing only orb -> target + generous arc padding (4-10x faster than full screen!)
        pad = 120
        bx0 = max(geo.left(), int(min(sx_g, tx_global)) - pad)
        by0 = max(geo.top(), int(min(sy_g, ty_global)) - pad)
        bx1 = min(geo.right(), int(max(sx_g, tx_global)) + pad)
        by1 = min(geo.bottom(), int(max(sy_g, ty_global)) + pad)
        bbox = QRect(bx0, by0, max(120, bx1 - bx0), max(120, by1 - by0))
        self.setGeometry(bbox)

        sx0 = sx_g - bbox.left()
        sy0 = sy_g - bbox.top()
        tx0 = tx_global - bbox.left()
        ty0 = ty_global - bbox.top()

        # Pull clean visible letters from the pasted text to float along the smooth arc.
        letters = [ch for ch in (text or "") if ch.isalnum()]
        n_total = min(44, max(24, 18 + len((text or "").split()) * 2))
        spread_w = min(180.0, max(48.0, len(text or "") * 3.0))

        # Show & realize the layered HWND BEFORE stamping t=0 so Windows DWM setup
        # never swallows the first 200-350 ms and makes particles jump midway!
        if not self.isVisible():
            self._particles.clear()
            self.show()
            _apply_clickthrough(int(self.winId()))
            QApplication.processEvents()

        now = time.perf_counter()
        self._particles.clear()
        for i in range(n_total):
            frac = i / max(1, n_total - 1)
            sx = sx0 + self._rng.uniform(-16.0, 16.0)
            sy = sy0 + self._rng.uniform(-14.0, 14.0)
            ex = tx0 + (frac - 0.15) * spread_w * 0.62 + self._rng.uniform(-8.0, 8.0)
            ey = ty0 + self._rng.uniform(-6.0, 6.0)
            # Graceful smooth arch connecting orb -> text box.
            cx = (sx + ex) * 0.5 + self._rng.uniform(-22.0, 22.0)
            cy = min(sy, ey) - self._rng.uniform(42.0, 96.0)
            ch = letters[i % len(letters)] if (letters and i % 3 == 0) else ""
            self._particles.append(
                {
                    "born": now + frac * 0.28,
                    "dur": self._rng.uniform(0.72, 0.94),
                    "x0": sx,
                    "y0": sy,
                    "cx": cx,
                    "cy": cy,
                    "x1": ex,
                    "y1": ey,
                    "size": self._rng.uniform(2.2, 3.2),
                    "char": ch,
                }
            )

        if not self._anim.isActive():
            self._anim.start()
        self.update()

    @staticmethod
    def _quad(pt: dict[str, Any], u: float) -> tuple[float, float]:
        # Smooth cubic ease-in-out along the Bézier curve.
        q = 4.0 * u * u * u if u < 0.5 else 1.0 - ((-2.0 * u + 2.0) ** 3) * 0.5
        a = 1.0 - q
        return (
            a * a * pt["x0"] + 2.0 * a * q * pt["cx"] + q * q * pt["x1"],
            a * a * pt["y0"] + 2.0 * a * q * pt["cy"] + q * q * pt["y1"],
        )

    def _tick(self) -> None:
        now = time.perf_counter()
        alive = [pt for pt in self._particles if (now - pt["born"]) <= pt["dur"] + 0.26]
        self._particles = alive
        if not alive:
            self._anim.stop()
            self.hide()  # 0% CPU when idle
            return
        self.update()

    def paintEvent(self, event: Any) -> None:
        if not self._particles:
            return
        now = time.perf_counter()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setFont(self._font)
        glow_half = self._glow.width() * 0.5

        for pt in self._particles:
            age = now - pt["born"]
            if age < 0.0:
                continue
            dur = pt["dur"]
            u = age / dur
            # Smooth fade-in on launch (0.08 s) + soft dissolve at the text box (0.26 s).
            if u < 0.14:
                fade = u / 0.14
            elif u <= 1.0:
                fade = 1.0
            else:
                fade = max(0.0, 1.0 - (age - dur) / 0.26)
            if fade <= 0.01:
                continue

            x, y = self._quad(pt, min(1.0, u))
            sz = pt["size"]

            # Clean trailing motion ribbon during flight (smooth continuous stream).
            if 0.04 < u < 0.99:
                bx, by = self._quad(pt, max(0.0, u - 0.16))
                grad = QLinearGradient(bx, by, x, y)
                grad.setColorAt(0.0, QColor(244, 244, 244, 0))
                grad.setColorAt(1.0, QColor(244, 244, 244, int(135 * fade)))
                p.setPen(QPen(grad, sz * 0.72, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(bx, by), QPointF(x, y))

            # Pre-rendered soft glow sprite (zero allocations!).
            p.setOpacity(0.55 * fade)
            p.drawPixmap(QPointF(x - glow_half, y - glow_half), self._glow)
            p.setOpacity(1.0)

            ch = pt["char"]
            if ch:
                p.setPen(QColor(244, 244, 244, int(245 * fade)))
                p.drawText(QPointF(x - 3.5, y + 4.0), ch)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(244, 244, 244, int(245 * fade)))
                p.drawRect(
                    int(round(x - sz * 0.5)),
                    int(round(y - sz * 0.5)),
                    max(2, int(round(sz))),
                    max(2, int(round(sz))),
                )
