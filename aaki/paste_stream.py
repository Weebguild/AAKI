"""Ultra-light pure transparent directional ASCII whisper firing toward the text field.

Zero box, zero background, zero readable-word truncation:
  - Compact 176x176 px click-through surface centered on the orb.
  - Aims strictly in the direction of the active window/text field (atan2).
  - Pure monochrome bone-white (#f4f4f4) illegible ASCII glyphs drift and taper
    cleanly outward over ~0.58 s (<0.4 ms/frame, 0% CPU when idle).
"""

from __future__ import annotations

import ctypes
import math
import random
import sys
import time
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QWidget

_GLYPHS = ".,:;~-=+/\\|()[]1ijlftxvnz#%@*"


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def _direction_angle_from_orb(orb_center: QPoint, dpr: float) -> float:
    """Return unit direction angle (radians) from the orb toward the active foreground window."""
    if sys.platform != "win32":
        return math.pi  # default left
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if hwnd:
        wr = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            tx = ((wr.left + wr.right) * 0.5) / dpr
            ty = (wr.top + (wr.bottom - wr.top) * 0.58) / dpr
            dx = tx - orb_center.x()
            dy = ty - orb_center.y()
            if math.hypot(dx, dy) > 12.0:
                return math.atan2(dy, dx)
    # Fallback: aim toward screen center
    scr = QApplication.primaryScreen()
    if scr:
        c = scr.geometry().center()
        dx = c.x() - orb_center.x()
        dy = c.y() - orb_center.y()
        if math.hypot(dx, dy) > 12.0:
            return math.atan2(dy, dx)
    return math.pi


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


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


class PasteStreamOverlay(QWidget):
    """Tiny transparent click-through directional ASCII whisper firing toward the text field."""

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

        self._size = 196
        self._font = QFont("Consolas")
        self._font.setStyleHint(QFont.StyleHint.Monospace)
        self._font.setPixelSize(10)
        self._font.setWeight(QFont.Weight.DemiBold)
        self._rng = random.Random()

        self._grains: list[dict[str, Any]] = []
        self._t0 = 0.0
        self._total_dur = 0.65

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)
        self.stream_requested.connect(self._launch)

    def _launch(self, orb_global_center: QPoint, _text: str = "") -> None:
        scr = next(
            (s for s in QApplication.screens() if s.geometry().contains(orb_global_center)),
            QApplication.primaryScreen(),
        )
        dpr = max(1.0, float(scr.devicePixelRatio())) if scr else 1.0
        ang = _direction_angle_from_orb(orb_global_center, dpr)

        half = self._size // 2
        self.setGeometry(QRect(orb_global_center.x() - half, orb_global_center.y() - half, self._size, self._size))

        # Build a tight, organic cone of illegible bone-white ASCII glyphs shooting outward.
        self._grains.clear()
        for i in range(28):
            spread = self._rng.gauss(0.0, 0.24)
            ga = ang + spread
            r_start = self._rng.uniform(22.0, 32.0)
            r_end = self._rng.uniform(54.0, 92.0)
            self._grains.append(
                {
                    "ang": ga,
                    "r0": r_start,
                    "r1": r_end,
                    "born": self._rng.uniform(0.0, 0.16),
                    "dur": self._rng.uniform(0.32, 0.48),
                    "ch": self._rng.choice(_GLYPHS),
                    "flip_at": self._rng.uniform(0.06, 0.12),
                }
            )
        self._total_dur = 0.66

        if not self.isVisible():
            self.show()
            _apply_clickthrough(int(self.winId()))
            QApplication.processEvents()

        self._t0 = time.perf_counter()
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    def _tick(self) -> None:
        if (time.perf_counter() - self._t0) >= self._total_dur:
            self._grains.clear()
            self._anim.stop()
            self.hide()  # 0% CPU when idle
            return
        self.update()

    def paintEvent(self, event: Any) -> None:
        if not self._grains:
            return
        t = time.perf_counter() - self._t0
        c = self._size * 0.5
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.setFont(self._font)

        for g in self._grains:
            age = t - g["born"]
            if age < 0.0:
                continue
            u = age / g["dur"]
            if u >= 1.0:
                continue
            # Smooth fast-out cubic deceleration (snappy release, soft dissolve).
            eased = 1.0 - (1.0 - u) ** 3
            r = g["r0"] + (g["r1"] - g["r0"]) * eased
            x = c + math.cos(g["ang"]) * r
            y = c + math.sin(g["ang"]) * r
            # Soft fade-in + gentle taper fade-out.
            alpha = int(255 * _clamp01(u / 0.14) * ((1.0 - u) ** 1.35))
            if alpha < 12:
                continue
            # Occasional subtle glyph shimmer as it drifts.
            idx = int(age / g["flip_at"])
            ch = _GLYPHS[(ord(g["ch"]) + idx * 7) % len(_GLYPHS)] if idx > 0 else g["ch"]
            p.setPen(QColor(244, 244, 244, alpha))
            p.drawText(QPointF(x - 3.0, y + 3.5), ch)
