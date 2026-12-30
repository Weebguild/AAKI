"""Approved converging fluid-resistance ASCII stream firing from AAKI's orb toward the text field.

Exact 1:1 port of the approved preview:
  - 3-stage fluidEase(): viscous pull-away -> elastic snap-release -> laminar converge.
  - Wide release off the orb's front hemisphere pinching cleanly to a narrow tip.
  - Poppy bone-white (#FFFFFF bold core + #F4F4F0 edge) with pre-rendered soft glow sprites
    and subtle additive neck haze. Zero box, zero background, 0% CPU when hidden.
"""

from __future__ import annotations

import ctypes
import math
import random
import sys
import time
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QWidget

_TIER_EDGE = ".,:;~-"
_TIER_MID = "()/|1ijltfxvnz"
_TIER_CORE = "*#%&8$@"
_ALL_GLYPHS = _TIER_EDGE + _TIER_MID + _TIER_CORE


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("flags", ctypes.c_ulong),
        ("hwndActive", ctypes.c_void_p),
        ("hwndFocus", ctypes.c_void_p),
        ("hwndCapture", ctypes.c_void_p),
        ("hwndMenuOwner", ctypes.c_void_p),
        ("hwndMoveSize", ctypes.c_void_p),
        ("hwndCaret", ctypes.c_void_p),
        ("rcCaret", _RECT),
    ]


def get_target_point_px() -> tuple[int, int] | None:
    """Best physical screen coordinate for the active text field (caret -> cursor -> window)."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if hwnd:
        tid = user32.GetWindowThreadProcessId(hwnd, None)
        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if tid and user32.GetGUIThreadInfo(tid, ctypes.byref(gti)) and gti.hwndCaret:
            rc = gti.rcCaret
            if (rc.bottom - rc.top) > 0:
                pt = _POINT(rc.left, (rc.top + rc.bottom) // 2)
                if user32.ClientToScreen(gti.hwndCaret, ctypes.byref(pt)):
                    return int(pt.x), int(pt.y)
        wr = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            cur = _POINT()
            if user32.GetCursorPos(ctypes.byref(cur)):
                if wr.left <= cur.x <= wr.right and wr.top <= cur.y <= wr.bottom:
                    return int(cur.x), int(cur.y)
            return int((wr.left + wr.right) * 0.5), int(wr.top + (wr.bottom - wr.top) * 0.65)
    cur = _POINT()
    if user32.GetCursorPos(ctypes.byref(cur)):
        return int(cur.x), int(cur.y)
    return None


def _direction_angle_from_orb(orb_center: QPoint, dpr: float, saved_px: tuple[int, int] | None = None) -> float:
    """Return unit direction angle (radians) from the orb toward the captured text field."""
    target_px = saved_px or get_target_point_px()
    if target_px is not None:
        tx = target_px[0] / dpr
        ty = target_px[1] / dpr
        dx = tx - orb_center.x()
        dy = ty - orb_center.y()
        if math.hypot(dx, dy) > 12.0:
            return math.atan2(dy, dx)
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


def _fluid_ease(u: float) -> float:
    """Sticky viscous pull-away -> elastic snap-release -> calm laminar converge."""
    if u < 0.28:
        k = u / 0.28
        return 0.11 * (k * k)
    if u < 0.62:
        k = (u - 0.28) / 0.34
        return 0.11 + 0.58 * (0.5 - 0.5 * math.cos(k * math.pi))
    k = (u - 0.62) / 0.38
    return 0.69 + 0.31 * (1.0 - (1.0 - k) ** 2.6)


def _make_glow_sprite(size: int = 22) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = size * 0.5
    grad = QRadialGradient(c, c, c)
    grad.setColorAt(0.0, QColor(255, 255, 255, 225))
    grad.setColorAt(0.32, QColor(255, 255, 255, 110))
    grad.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(c, c), c, c)
    p.end()
    return pm


class PasteStreamOverlay(QWidget):
    """Frameless transparent converging fluid ASCII stream fired toward the active text box."""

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

        self._glow = _make_glow_sprite(22)
        self._font_core = QFont("Consolas")
        self._font_core.setStyleHint(QFont.StyleHint.Monospace)
        self._font_core.setPixelSize(11)
        self._font_core.setWeight(QFont.Weight.Bold)
        self._font_edge = QFont("Consolas")
        self._font_edge.setStyleHint(QFont.StyleHint.Monospace)
        self._font_edge.setPixelSize(9)
        self._font_edge.setWeight(QFont.Weight.Medium)

        self._rng = random.Random()
        self._particles: list[dict[str, Any]] = []
        self._saved_target_px: tuple[int, int] | None = None
        self._orb_local = QPointF(0.0, 0.0)
        self._ang = math.pi
        self._t0 = 0.0
        self._total_dur = 1.18

        self._anim = QTimer(self)
        self._anim.setInterval(20)
        self._anim.timeout.connect(self._tick)
        self.stream_requested.connect(self._launch)

    def capture_target(self) -> None:
        """Lock the direction toward the active text field when dictation starts."""
        self._saved_target_px = get_target_point_px()

    def _launch(self, orb_global_center: QPoint, _text: str = "") -> None:
        scr = next(
            (s for s in QApplication.screens() if s.geometry().contains(orb_global_center)),
            QApplication.primaryScreen(),
        )
        if not scr:
            return
        geo = scr.geometry()
        dpr = max(1.0, float(scr.devicePixelRatio()))
        ang = _direction_angle_from_orb(orb_global_center, dpr, self._saved_target_px)
        self._saved_target_px = None
        self._ang = ang

        # Tight bounding box strictly covering the cone from orb -> tip (+padding).
        max_reach = 215.0
        sx = float(orb_global_center.x())
        sy = float(orb_global_center.y())
        ex = sx + math.cos(ang) * max_reach
        ey = sy + math.sin(ang) * max_reach
        pad = 54
        bx0 = max(geo.left(), int(min(sx, ex)) - pad)
        by0 = max(geo.top(), int(min(sy, ey)) - pad)
        bx1 = min(geo.right(), int(max(sx, ex)) + pad)
        by1 = min(geo.bottom(), int(max(sy, ey)) + pad)
        bbox = QRect(bx0, by0, max(110, bx1 - bx0), max(110, by1 - by0))
        self.setGeometry(bbox)
        self._orb_local = QPointF(sx - bbox.left(), sy - bbox.top())

        # Show & realize HWND BEFORE stamping t=0 so frame 1 is always u=0.0.
        if not self.isVisible():
            self._particles.clear()
            self.show()
            _apply_clickthrough(int(self.winId()))
            QApplication.processEvents()

        self._particles.clear()
        n = 36
        for i in range(n):
            frac = i / max(1, n - 1)
            lane = self._rng.uniform(-1.0, 1.0)
            self._particles.append(
                {
                    "delay": frac * 0.22 + self._rng.uniform(0.0, 0.04),
                    "dur": self._rng.uniform(0.68, 0.86),
                    "start_y": lane * 22.0,
                    "end_y": lane * 2.8,
                    "reach": self._rng.uniform(155.0, 198.0),
                    "arch": self._rng.uniform(-10.0, 10.0),
                    "phase": self._rng.uniform(0.0, math.tau),
                    "seed": self._rng.random(),
                    "flip_rate": self._rng.uniform(10.0, 16.0),
                    "is_core": abs(lane) < 0.48,
                }
            )
        self._total_dur = 1.18
        self._t0 = time.perf_counter()
        if not self._anim.isActive():
            self._anim.start()
        self.update()

    def _tick(self) -> None:
        if (time.perf_counter() - self._t0) >= self._total_dur:
            self._particles.clear()
            self._anim.stop()
            self.hide()  # 0% CPU when idle
            return
        self.update()

    def paintEvent(self, event: Any) -> None:
        if not self._particles:
            return
        t = time.perf_counter() - self._t0
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Rotate into the stream's local frame (orb at origin, +X pointing toward text box).
        p.translate(self._orb_local)
        p.rotate(math.degrees(self._ang))

        # Soft additive white neck where the stream pulls off the orb.
        if t < 0.72:
            neck_a = int(math.sin(min(1.0, t / 0.72) * math.pi) * 62)
            ng = QLinearGradient(18.0, 0.0, 128.0, 0.0)
            ng.setColorAt(0.0, QColor(255, 255, 255, neck_a))
            ng.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ng)
            p.drawEllipse(QPointF(62.0, 0.0), 50.0, 19.0 * (1.0 - 0.35 * (t / 0.72)))

        glow_half = self._glow.width() * 0.5
        for pt in self._particles:
            age = t - pt["delay"]
            if age < 0.0:
                continue
            u = age / pt["dur"]
            if u >= 1.0:
                continue

            e = _fluid_ease(u)
            pinch = (1.0 - e) ** 1.35
            wave = math.sin(u * math.pi * 2.2 + pt["phase"]) * 5.0 * (1.0 - e)
            x = 20.0 + e * pt["reach"]
            y = pt["start_y"] * pinch + pt["end_y"] * (1.0 - pinch) + math.sin(e * math.pi) * pt["arch"] + wave

            fade_in = min(1.0, u / 0.12)
            fade_out = (1.0 - (u - 0.74) / 0.26) ** 1.6 if u > 0.74 else 1.0
            alpha = fade_in * fade_out
            if alpha <= 0.02:
                continue

            # Fast translucent velocity streak during elastic snap-release (zero per-frame gradient allocs).
            if 0.18 < u < 0.82:
                ep = _fluid_ease(max(0.0, u - 0.06))
                pp = (1.0 - ep) ** 1.35
                px = 20.0 + ep * pt["reach"]
                py = pt["start_y"] * pp + pt["end_y"] * (1.0 - pp) + math.sin(ep * math.pi) * pt["arch"]
                p.setPen(
                    QPen(
                        QColor(255, 255, 255, int(92 * alpha)),
                        1.25 if pt["is_core"] else 0.8,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                    )
                )
                p.drawLine(QPointF(px, py), QPointF(x, y))

            # Pre-rendered soft additive bloom behind poppy bone-white glyphs.
            p.setOpacity((0.46 if pt["is_core"] else 0.24) * alpha)
            p.drawPixmap(QPointF(x - glow_half, y - glow_half), self._glow)
            p.setOpacity(1.0)

            bucket = int(age * pt["flip_rate"])
            g_idx = int(pt["seed"] * 100 + bucket * 13)
            if pt["is_core"] and u < 0.65:
                ch = _TIER_CORE[g_idx % len(_TIER_CORE)]
            elif u > 0.70:
                ch = _TIER_EDGE[g_idx % len(_TIER_EDGE)]
            else:
                ch = _ALL_GLYPHS[g_idx % len(_ALL_GLYPHS)]

            if pt["is_core"]:
                p.setFont(self._font_core)
                p.setPen(QColor(255, 255, 255, int(255 * alpha)))
            else:
                p.setFont(self._font_edge)
                p.setPen(QColor(244, 244, 240, int(222 * alpha)))
            p.drawText(QPointF(x - 3.5, y + 4.0), ch)
