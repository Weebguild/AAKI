"""Compact, silky 60 FPS orb-side shimmer-to-text ribbon for AAKI dictation.

Replaces the cross-screen flying overlay with a tight (~260x56 px) frameless,
click-through obsidian-and-bone-white ribbon anchored 10 px beside the orb.
Words resolve left-to-right from soft shimmering dust into crisp #f4f4f4 text,
hold briefly, and dissolve smoothly at 0% CPU when hidden.
"""

from __future__ import annotations

import ctypes
import random
import sys
import time
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QWidget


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


def _make_glow_sprite(size: int = 16) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    c = size * 0.5
    grad = QRadialGradient(c, c, c)
    grad.setColorAt(0.0, QColor(244, 244, 244, 215))
    grad.setColorAt(0.32, QColor(244, 244, 244, 95))
    grad.setColorAt(1.0, QColor(244, 244, 244, 0))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(c, c), c, c)
    p.end()
    return pm


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _smooth(v: float) -> float:
    x = _clamp01(v)
    return x * x * (3.0 - 2.0 * x)


class PasteStreamOverlay(QWidget):
    """Frameless 260x56 click-through ribbon showing shimmering words resolve beside the orb."""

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

        self._font = QFont("Segoe UI")
        self._font.setPixelSize(13)
        self._font.setWeight(QFont.Weight.Medium)
        self._glow = _make_glow_sprite(14)
        self._rng = random.Random()

        self._words: list[dict[str, Any]] = []
        self._grains: list[dict[str, float]] = []
        self._t0 = 0.0
        self._total_dur = 2.0
        self._ribbon_w = 240
        self._ribbon_h = 46

        self._anim = QTimer(self)
        self._anim.setInterval(16)
        self._anim.timeout.connect(self._tick)
        self.stream_requested.connect(self._launch)

    def _screen_for(self, pt: QPoint) -> Any:
        for scr in QApplication.screens():
            if scr.geometry().contains(pt):
                return scr
        return QApplication.primaryScreen()

    def _fit_words(self, text: str, max_px: float) -> list[str]:
        from PySide6.QtGui import QFontMetricsF

        fm = QFontMetricsF(self._font)
        raw = (text or "").strip().split()
        if not raw:
            return []
        picked: list[str] = []
        space_w = fm.horizontalAdvance(" ")
        used = 0.0
        for i, wd in enumerate(raw):
            ww = fm.horizontalAdvance(wd)
            need = ww if not picked else used + space_w + ww
            if need > max_px and picked:
                picked[-1] = picked[-1].rstrip(",.;:") + "…"
                break
            picked.append(wd)
            used = need
            if i >= 6 and len(raw) > i + 1:
                picked[-1] = picked[-1].rstrip(",.;:") + "…"
                break
        return picked

    def _launch(self, orb_global_center: QPoint, text: str) -> None:
        from PySide6.QtGui import QFontMetricsF

        scr = self._screen_for(orb_global_center)
        if not scr:
            return
        geo = scr.geometry()

        words = self._fit_words(text, 224.0)
        if not words:
            return

        fm = QFontMetricsF(self._font)
        pad_x = 16.0
        space_w = fm.horizontalAdvance(" ")
        cur_x = pad_x
        word_items: list[dict[str, Any]] = []
        for i, wd in enumerate(words):
            ww = fm.horizontalAdvance(wd)
            word_items.append(
                {
                    "text": wd,
                    "x": cur_x,
                    "w": ww,
                    "start": 0.04 + i * 0.068,
                }
            )
            cur_x += ww + space_w

        rw = int(max(92.0, min(268.0, cur_x - space_w + pad_x)))
        rh = 44
        self._ribbon_w = rw
        self._ribbon_h = rh

        # Anchor cleanly beside the orb (flip side automatically near screen edges).
        gap = 38  # orb radius (~31) + clean margin
        open_left = orb_global_center.x() >= geo.center().x()
        if open_left:
            rx = orb_global_center.x() - gap - rw
        else:
            rx = orb_global_center.x() + gap
        rx = max(geo.left() + 8, min(geo.right() - rw - 8, rx))
        ry = max(geo.top() + 8, min(geo.bottom() - rh - 8, orb_global_center.y() - rh // 2))
        self.setGeometry(QRect(rx, ry, rw, rh))

        # Build subtle local shimmer grains starting from the orb-facing edge into each word.
        src_edge_x = float(rw - 4) if open_left else 4.0
        self._grains.clear()
        for wi in word_items:
            for _ in range(5):
                tx = wi["x"] + self._rng.uniform(0.0, wi["w"])
                ty = rh * 0.5 + self._rng.uniform(-7.0, 7.0)
                sx = src_edge_x if abs(tx - src_edge_x) < 110 else (tx - (18.0 if not open_left else -18.0))
                sy = rh * 0.5 + self._rng.uniform(-10.0, 10.0)
                self._grains.append(
                    {
                        "born": wi["start"] - 0.03 + self._rng.uniform(0.0, 0.11),
                        "dur": self._rng.uniform(0.24, 0.36),
                        "x0": sx,
                        "y0": sy,
                        "x1": tx,
                        "y1": ty,
                        "sz": self._rng.uniform(1.6, 2.6),
                    }
                )

        self._words = word_items
        last_start = word_items[-1]["start"]
        self._clear_at = last_start + 1.30
        self._total_dur = self._clear_at + len(word_items) * 0.025 + 0.42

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
            self._words.clear()
            self._grains.clear()
            self._anim.stop()
            self.hide()  # 0% CPU when idle
            return
        self.update()

    def paintEvent(self, event: Any) -> None:
        if not self._words:
            return
        t = time.perf_counter() - self._t0
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Smooth ribbon envelope fade in/out.
        env_in = _smooth(t / 0.16)
        env_out = 1.0 - _smooth((t - (self._total_dur - 0.30)) / 0.30)
        env = env_in * env_out
        if env <= 0.01:
            return

        # Sleek matte obsidian pill (#0b0b0c) with whisper-thin hairline border.
        rect = QRectF(0.75, 0.75, self._ribbon_w - 1.5, self._ribbon_h - 1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 14.0, 14.0)
        p.setBrush(QColor(11, 11, 13, int(218 * env)))
        p.setPen(QPen(QColor(244, 244, 244, int(36 * env)), 1.0))
        p.drawPath(path)

        # Shimmering bone-white dust grains resolving into each word.
        glow_half = self._glow.width() * 0.5
        for g in self._grains:
            age = t - g["born"]
            if age < 0.0:
                continue
            u = age / g["dur"]
            if u > 1.25:
                continue
            q = _smooth(min(1.0, u))
            fade = (1.0 if u <= 1.0 else max(0.0, 1.0 - (u - 1.0) / 0.25)) * env
            gx = g["x0"] + (g["x1"] - g["x0"]) * q
            gy = g["y0"] + (g["y1"] - g["y0"]) * q
            p.setOpacity(0.50 * fade)
            p.drawPixmap(QPointF(gx - glow_half, gy - glow_half), self._glow)
            p.setOpacity(1.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(244, 244, 244, int(235 * fade)))
            sz = g["sz"]
            p.drawRect(int(round(gx - sz * 0.5)), int(round(gy - sz * 0.5)), max(1, int(round(sz))), max(1, int(round(sz))))

        # Word-by-word soft ghost-blur -> crisp #f4f4f4 resolve.
        p.setFont(self._font)
        fm = p.fontMetrics()
        base_y = (self._ribbon_h + fm.ascent() - fm.descent()) * 0.5

        for i, wi in enumerate(self._words):
            if t < wi["start"]:
                continue
            if t >= self._clear_at:
                c = _clamp01((t - self._clear_at - i * 0.024) / 0.34)
                op = (1.0 - _smooth(c)) * env
                lift = -3.0 * _smooth(c)
                spread = 2.4 * c
            else:
                r = _smooth((t - wi["start"]) / 0.34)
                op = (0.18 + 0.82 * r) * env
                lift = 2.2 * (1.0 - r)
                spread = 2.6 * (1.0 - r)
            if op <= 0.01:
                continue

            x = wi["x"]
            y = base_y + lift
            # Subtle horizontal ghost-blur while resolving/dissolving (ultra-fast, silky 60 FPS).
            if spread > 0.25:
                p.setPen(QColor(244, 244, 244, int(68 * op)))
                p.drawText(QPointF(x - spread, y), wi["text"])
                p.drawText(QPointF(x + spread, y), wi["text"])
            p.setPen(QColor(244, 244, 244, int(246 * op)))
            p.drawText(QPointF(x, y), wi["text"])
