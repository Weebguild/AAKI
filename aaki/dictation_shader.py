"""Dedicated circular ASCII dictation orb shader for AAKI.

Completely separate from aaki/orb_shader.py (which stays untouched).
Combines GlyphMound's monochrome matte-obsidian (#0b0b0b) + shimmering 4-tier
bone-white (#f4f4f4) ASCII grains & curved particle streaks with AAKI's smooth
multi-harmonic idle orb breathing motion.
"""

from __future__ import annotations

import math
import random
from typing import Any

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient

# Exact 4-tier character density ramp inspired by GlyphMound (sparse edge -> heavy core).
_TIER_FAINT = ".,:;~-=+'"
_TIER_LOW = "()/|1?ijltfrxvnuczj"
_TIER_MID = "JUYXCLQ0Zmwqpdbkhao"
_TIER_HIGH = "*#%&8$BMW@"


def _hash_noise(a: int, b: int, c: int) -> float:
    s = math.sin(a * 12.9898 + b * 78.233 + c * 37.719) * 43758.5453
    return s - math.floor(s)


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _pick_char(level: float, seed: float) -> str:
    if level < 0.14:
        tier = _TIER_FAINT
    elif level < 0.40:
        tier = _TIER_LOW
    elif level < 0.66:
        tier = _TIER_MID
    else:
        tier = _TIER_HIGH
    return tier[int(seed * len(tier)) % len(tier)]


class AsciiDictationShader:
    """Fast (~1.5-2.5 ms/frame) QPainter-based circular ASCII dictation orb + paste release."""

    def __init__(self, size: int = 140) -> None:
        self.size = int(size)
        self._buf = QImage(self.size, self.size, QImage.Format.Format_ARGB32_Premultiplied)
        self._glow = QImage(self.size // 2, self.size // 2, QImage.Format.Format_ARGB32_Premultiplied)
        self._chars: dict[tuple[int, int], str] = {}
        self._particles: list[dict[str, float]] = []
        self._paste_time: float = -10.0
        self._rng = random.Random(42)

        # Finer monospace pitch so glyphs form a sleek, shimmering spherical cloud (no chunky letters).
        self._cell_px = max(5.0, self.size / 26.0)
        self._font = QFont("Consolas")
        self._font.setStyleHint(QFont.StyleHint.Monospace)
        self._font.setPixelSize(max(6, int(round(self._cell_px * 1.10))))
        self._font.setWeight(QFont.Weight.DemiBold)

    def trigger_paste(self, t_wall: float) -> None:
        """Trigger a brief soft brightness bloom as PasteStreamOverlay carries grains to the box."""
        self._paste_time = t_wall
        self._particles.clear()

    @staticmethod
    def _quad(p: dict[str, float], u: float) -> tuple[float, float]:
        q = 4.0 * u * u * u if u < 0.5 else 1.0 - ((-2.0 * u + 2.0) ** 3) * 0.5
        a = 1.0 - q
        x = a * a * p["x0"] + 2.0 * a * q * p["cx"] + q * q * p["x1"]
        y = a * a * p["y0"] + 2.0 * a * q * p["cy"] + q * q * p["y1"]
        return x, y

    def render_qimage(
        self,
        t: float,
        t_wall: float,
        level: float = 0.0,
        thinking: bool = False,
        paste_age: float | None = None,
    ) -> QImage:
        """Render one ARGB32_Premultiplied frame of the ASCII dictation orb."""
        s = float(self.size)
        cx = s * 0.5
        cy = s * 0.5
        base_r = s * 0.315
        lv_in = _clamp01(level)
        if paste_age is None:
            paste_age = t_wall - self._paste_time

        # Smooth density envelope: bright full orb in listening, compact swirling core in thinking.
        if thinking:
            env = 0.56 + 0.08 * math.sin(t_wall * 3.8)
        else:
            env = 0.88 + 0.16 * lv_in
        paste_bloom = max(0.0, 1.0 - paste_age / 0.24) if 0.0 <= paste_age < 0.24 else 0.0

        self._buf.fill(Qt.GlobalColor.transparent)
        p = QPainter(self._buf)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Organic breathing contour path matching idle orb fluidity.
        path = QPainterPath()
        wobble_amp = (0.044 + 0.040 * lv_in) if not thinking else 0.018
        steps = 56
        for i in range(steps + 1):
            ang = (i / steps) * math.tau
            dr = (
                math.sin(ang * 3.0 + t * 2.1) * wobble_amp
                + math.cos(ang * 5.0 - t * 1.6) * (wobble_amp * 0.52)
                + math.sin(ang * 2.0 + t * 1.2) * (wobble_amp * 0.40)
            )
            rr = base_r * (1.0 + dr)
            x = cx + math.cos(ang) * rr
            y = cy + math.sin(ang) * rr
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        path.closeSubpath()

        # Deep obsidian backing + soft bright white halo so glyphs POP on dark & low-contrast windows.
        halo = QRadialGradient(cx, cy, base_r * 1.34)
        halo.setColorAt(0.0, QColor(5, 5, 7, 250))
        halo.setColorAt(0.64, QColor(6, 6, 9, 224))
        halo.setColorAt(0.84, QColor(255, 255, 255, int(28 + 44 * paste_bloom + (18 if not thinking else 0))))
        halo.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setBrush(halo)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), base_r * 1.34, base_r * 1.34)

        # Shimmering 4-tier ASCII glyph field inside & gently escaping the contour.
        p.setFont(self._font)
        fm = p.fontMetrics()
        pitch = self._cell_px
        cols = int(s / pitch)
        rows = int(s / pitch)
        tick_bucket = int(t_wall * 12.0)  # ~12 Hz organic grain flicker (matches GlyphMound)
        half = pitch * 0.5
        ascent_off = (fm.ascent() - fm.descent()) * 0.5

        for r_idx in range(rows):
            gy = (r_idx + 0.5) * pitch
            dy = (gy - cy) / base_r
            for c_idx in range(cols):
                gx = (c_idx + 0.5) * pitch
                dx = (gx - cx) / base_r
                dist = math.sqrt(dx * dx + dy * dy)
                if dist > 1.24:
                    continue
                ang = math.atan2(dy, dx)
                # Flowing internal wave (inherits idle orb liquid drift)
                wave = (
                    math.sin(dx * 2.8 + t * 2.4 + math.cos(dy * 2.2 - t * 1.7) * 0.9) * 0.5
                    + math.cos(dy * 3.1 - t * 2.0 + math.sin(ang * 2.0 + t * 1.4) * 0.6) * 0.5
                )
                edge_r = 0.98 + math.sin(ang * 3.0 + t * 2.1) * wobble_amp + math.cos(ang * 5.0 - t * 1.6) * (wobble_amp * 0.52)
                margin = edge_r - dist

                n = _hash_noise(c_idx, r_idx, tick_bucket)
                if margin < 0.0:
                    # Sparse loose edge glyphs floating just outside the orb contour.
                    if margin < -0.22:
                        continue
                    if n > (0.09 + 0.14 * lv_in) * env:
                        continue
                    glv = 0.05 + 0.08 * n
                    alpha = int(255 * (0.28 * env + 0.25 * paste_bloom))
                else:
                    # Core-to-edge density shaped like a glowing spherical grain mound.
                    radial = _clamp01((margin / max(0.35, edge_r)) ** 0.78)
                    if thinking:
                        # Subtle rotating orbital sheen makes thinking clearly distinct from listening.
                        orbit = 0.5 + 0.5 * math.cos(ang - t_wall * 3.8)
                        glv = _clamp01((radial * 0.62 + orbit * 0.42 + (0.5 + 0.5 * wave) * 0.18) * env + paste_bloom * 0.25)
                    else:
                        glv = _clamp01((radial * 0.84 + (0.5 + 0.5 * wave) * 0.34) * env + paste_bloom * 0.30)
                    if n < 0.12 * (1.0 - glv) and radial < 0.50:
                        continue
                    glv = _clamp01(glv * (0.82 + 0.30 * n))
                    alpha = int(255 * min(1.0, (0.42 + 0.58 * glv) * (0.84 + 0.16 * env)))

                if alpha < 18:
                    continue
                key = (c_idx, r_idx)
                if key not in self._chars or _hash_noise(c_idx + 7, r_idx + 3, tick_bucket) < 0.32:
                    self._chars[key] = _pick_char(glv, n)
                ch = self._chars[key]

                # Listening: crisp poppy pure white (#FFFFFF).
                # Thinking: subtly cooler pearl-silver (#DCE4F0) with a bright white orbiting highlight.
                if thinking:
                    orbit = 0.5 + 0.5 * math.cos(ang - t_wall * 3.8)
                    if orbit > 0.78:
                        p.setPen(QColor(255, 255, 255, min(255, int(alpha * 1.15))))
                    else:
                        p.setPen(QColor(214, 224, 238, int(alpha * 0.92)))
                elif glv > 0.58:
                    p.setPen(QColor(255, 255, 255, min(255, int(alpha * 1.18))))
                else:
                    p.setPen(QColor(246, 246, 242, alpha))
                p.drawText(QPointF(gx - fm.horizontalAdvance(ch) * 0.5, gy + ascent_off), ch)

        # Curved particle peel-off streaks after paste.
        alive: list[dict[str, float]] = []
        for pt in self._particles:
            age = t_wall - pt["born"]
            if age < 0.0:
                alive.append(pt)
                continue
            u = age / pt["dur"]
            if u > 1.38:
                continue
            alive.append(pt)
            fade = 1.0 if u <= 1.0 else max(0.0, 1.0 - (u - 1.0) / 0.38)
            x, y = self._quad(pt, min(1.0, u))
            if 0.05 < u < 1.0:
                bx, by = self._quad(pt, max(0.0, u - 0.10))
                grad = QLinearGradient(bx, by, x, y)
                grad.setColorAt(0.0, QColor(244, 244, 244, 0))
                grad.setColorAt(1.0, QColor(244, 244, 244, int(115 * fade)))
                p.setPen(QPen(grad, max(0.6, pt["size"] * 0.52), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(bx, by), QPointF(x, y))
            jx = self._rng.uniform(-0.8, 0.8) if u > 1.0 else 0.0
            jy = self._rng.uniform(-0.8, 0.8) if u > 1.0 else 0.0
            sz = pt["size"] * 0.82
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(244, 244, 244, int(235 * fade)))
            p.drawEllipse(QPointF(x + jx, y + jy), sz * 0.55, sz * 0.55)
        self._particles = alive

        # Lightweight soft additive glow pass (downscaled copy composited with Plus).
        p.end()
        gw, gh = self._glow.width(), self._glow.height()
        self._glow.fill(Qt.GlobalColor.transparent)
        gp = QPainter(self._glow)
        gp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        gp.drawImage(self._glow.rect(), self._buf)
        gp.end()

        out = QPainter(self._buf)
        out.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        out.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        out.setOpacity(0.68 + 0.28 * paste_bloom)
        out.drawImage(self._buf.rect(), self._glow)
        out.end()
        return self._buf
