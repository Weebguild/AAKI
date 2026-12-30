"""Frameless click-through particle stream flying from AAKI's orb into the active text box.

Matches GlyphMound's exact bone-white (#f4f4f4) glowing square grains + curved
motion-blur Bézier streaks launching left-to-right from the orb straight to the
focused caret / text box anywhere on screen. Runs at 0% CPU when idle.
"""

from __future__ import annotations

import ctypes
import random
import sys
import time
from ctypes import wintypes
from typing import Any

from PySide6.QtCore import QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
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


def _get_target_point_px() -> tuple[int, int]:
    """Return physical screen coords of the active text caret (with smart fallback)."""
    if sys.platform != "win32":
        pos = QApplication.primaryScreen().geometry().center() if QApplication.primaryScreen() else QPoint(640, 360)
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

        # Fallback for Electron/Chromium/VS Code: prefer cursor if inside the window,
        # otherwise aim at the active window's lower-center input zone.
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


class PasteStreamOverlay(QWidget):
    """Transparent full-screen click-through overlay that streams ASCII grains into the caret."""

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

        self._particles: list[dict[str, float]] = []
        self._rng = random.Random()
        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)

        self.stream_requested.connect(self._launch)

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
        self.setGeometry(geo)

        # Target in physical pixels -> convert to logical coords on this screen.
        tx_px, ty_px = _get_target_point_px()
        tx_global = tx_px / dpr
        ty_global = ty_px / dpr
        # If caret came back off-screen, aim slightly left/up from the orb.
        if not geo.contains(QPoint(int(tx_global), int(ty_global))):
            tx_global = orb_global_center.x() - 180
            ty_global = orb_global_center.y() - 60

        sx0 = float(orb_global_center.x() - geo.left())
        sy0 = float(orb_global_center.y() - geo.top())
        tx0 = float(tx_global - geo.left())
        ty0 = float(ty_global - geo.top())

        # Count grains gently scaled to text length (like GlyphMound: ~26-54 grains).
        word_count = max(1, len((text or "").split()))
        n_grains = min(54, max(26, 18 + word_count * 4))
        spread_w = min(220.0, max(48.0, len(text or "") * 3.8))
        now = time.monotonic()

        self._particles.clear()
        for i in range(n_grains):
            frac = i / max(1, n_grains - 1)
            sx = sx0 + self._rng.uniform(-26.0, 26.0)
            sy = sy0 + self._rng.uniform(-22.0, 22.0)
            # Land in a soft left-to-right band right at the text box caret.
            ex = tx0 + (frac - 0.15) * spread_w * 0.65 + self._rng.uniform(-16.0, 16.0)
            ey = ty0 + self._rng.uniform(-12.0, 12.0)
            # Graceful arched Bézier curve pulling slightly upward into the text box.
            cx = (sx + ex) * 0.5 + self._rng.uniform(-45.0, 45.0)
            cy = min(sy, ey) - self._rng.uniform(28.0, 96.0)
            self._particles.append(
                {
                    "born": now + frac * 0.24 + self._rng.uniform(0.0, 0.08),
                    "dur": self._rng.uniform(0.36, 0.56),
                    "x0": sx,
                    "y0": sy,
                    "cx": cx,
                    "cy": cy,
                    "x1": ex,
                    "y1": ey,
                    "size": self._rng.uniform(2.2, 3.6),
                }
            )

        if not self.isVisible():
            self.show()
            _apply_clickthrough(int(self.winId()))
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    @staticmethod
    def _quad(pt: dict[str, float], u: float) -> tuple[float, float]:
        q = 4.0 * u * u * u if u < 0.5 else 1.0 - ((-2.0 * u + 2.0) ** 3) * 0.5
        a = 1.0 - q
        return (
            a * a * pt["x0"] + 2.0 * a * q * pt["cx"] + q * q * pt["x1"],
            a * a * pt["y0"] + 2.0 * a * q * pt["cy"] + q * q * pt["y1"],
        )

    def _tick(self) -> None:
        now = time.monotonic()
        alive = [pt for pt in self._particles if (now - pt["born"]) <= pt["dur"] * 1.42]
        self._particles = alive
        if not alive:
            self._anim.stop()
            self.hide()  # 0% CPU when idle!
            return
        self.update()

    def paintEvent(self, event: Any) -> None:
        if not self._particles:
            return
        now = time.monotonic()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for pt in self._particles:
            age = now - pt["born"]
            if age < 0.0:
                continue
            u = age / pt["dur"]
            if u > 1.42:
                continue
            fade = 1.0 if u <= 1.0 else max(0.0, 1.0 - (u - 1.0) / 0.42)
            x, y = self._quad(pt, min(1.0, u))
            sz = pt["size"]

            # Motion-blur trailing streak matching GlyphMound reference screenshot.
            if 0.04 < u < 1.0:
                bx, by = self._quad(pt, max(0.0, u - 0.09))
                grad = QLinearGradient(bx, by, x, y)
                grad.setColorAt(0.0, QColor(244, 244, 244, 0))
                grad.setColorAt(1.0, QColor(244, 244, 244, int(130 * fade)))
                p.setPen(QPen(grad, sz * 0.72, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(bx, by), QPointF(x, y))

            # Lingering micro-jitter speck cloud at landing site.
            jx = self._rng.uniform(-1.4, 1.4) if u > 1.0 else 0.0
            jy = self._rng.uniform(-1.4, 1.4) if u > 1.0 else 0.0
            # Soft glow halo behind square bone-white grain head.
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(244, 244, 244, int(48 * fade)))
            gs = sz * 2.4
            p.drawEllipse(QPointF(x + jx, y + jy), gs * 0.5, gs * 0.5)
            # Crisp square bone-white grain head (#f4f4f4).
            p.setBrush(QColor(244, 244, 244, int(245 * fade)))
            p.drawRect(
                int(round(x + jx - sz * 0.5)),
                int(round(y + jy - sz * 0.5)),
                max(2, int(round(sz))),
                max(2, int(round(sz))),
            )
