"""Procedural fisheye chromatic glass-lens timer shader matching inspo_timer.mp4.

Completely separate from aaki/orb_shader.py (which stays untouched).
Renders a pitch-black crystal bubble with thick asymmetric RGB-dispersed glass
caustic arcs, a glowing amber/cyan inner droplet reflection, and bold white
countdown digits rolling continuously across a spherical fisheye lens warp
with vivid chromatic aberration.
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _load_font(px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/calibrib.ttf",
        "C:/Windows/Fonts/bahnschrift.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, px)
        except Exception:
            continue
    return ImageFont.load_default()


class TimerLensShader:
    """Real-time HiDPI fisheye chromatic glass countdown renderer."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.28, 1.28, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

        self._font_big = _load_font(int(self.size * 0.44))
        self._font_med = _load_font(int(self.size * 0.30))
        self._font_sm = _load_font(int(self.size * 0.22))
        self._strip_cache_key: tuple[str, str, str] | None = None
        self._strip_arr: np.ndarray | None = None

    def _format_label(self, sec: int) -> str:
        sec = max(0, int(sec))
        if sec >= 60:
            m, s = divmod(sec, 60)
            return f"{m}:{s:02d}"
        return str(sec)

    def _build_strip(self, prev_lbl: str, cur_lbl: str, next_lbl: str) -> np.ndarray:
        """Render a crisp 3-slot strip [prev | cur | next] so neighbors bend inside the rim."""
        key = (prev_lbl, cur_lbl, next_lbl)
        if self._strip_cache_key == key and self._strip_arr is not None:
            return self._strip_arr

        # Tighter slot spacing so adjacent digits curve visibly inside the marble
        slot_w = int(self.size * 0.54)
        total_w = slot_w * 3
        h = self.size
        strip = Image.new("L", (total_w, h), 0)
        draw = ImageDraw.Draw(strip)

        def pick_font(lbl: str):
            if len(lbl) <= 1:
                return self._font_big
            if len(lbl) == 2:
                return self._font_med
            return self._font_sm

        for idx, lbl in enumerate((prev_lbl, cur_lbl, next_lbl)):
            if not lbl:
                continue
            font = pick_font(lbl)
            bbox = draw.textbbox((0, 0), lbl, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = idx * slot_w + (slot_w - tw) / 2 - bbox[0]
            ty = (h - th) / 2 - bbox[1]
            draw.text((tx, ty), lbl, fill=255, font=font)

        arr = np.asarray(strip, dtype=np.float32) / 255.0
        self._strip_cache_key = key
        self._strip_arr = arr
        return arr

    def _sample_strip(self, strip: np.ndarray, ux: np.ndarray, uy: np.ndarray) -> np.ndarray:
        """Bilinear sample strip given ux in [0, 3], uy in [0, 1]."""
        h, w = strip.shape
        valid = (ux >= 0.0) & (ux <= 3.0) & (uy >= 0.0) & (uy <= 1.0)
        px = np.clip(ux * (w / 3.0), 0.0, w - 1.001)
        py = np.clip(uy * h, 0.0, h - 1.001)
        x0 = px.astype(np.int32)
        y0 = py.astype(np.int32)
        fx = px - x0
        fy = py - y0
        x1 = np.minimum(x0 + 1, w - 1)
        y1 = np.minimum(y0 + 1, h - 1)
        val = (
            strip[y0, x0] * (1.0 - fx) * (1.0 - fy)
            + strip[y0, x1] * fx * (1.0 - fy)
            + strip[y1, x0] * (1.0 - fx) * fy
            + strip[y1, x1] * fx * fy
        )
        return np.where(valid, val, 0.0)

    def render_rgba(
        self,
        remaining_s: float,
        total_s: float,
        t_wall: float,
        level: float = 0.0,
    ) -> np.ndarray:
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        rem = max(0.0, float(remaining_s))
        tot = max(1.0, float(total_s))
        frac = min(1.0, rem / tot)
        lvl = min(1.0, max(0.0, float(level)))

        # Gently breathing optical glass sphere
        glass_r = 0.93 + 0.010 * math.sin(t_wall * 1.35) + 0.025 * lvl
        # Subtle organic glass wobble around the contour
        wobble = 0.008 * np.sin(3.0 * th + t_wall * 0.9) + 0.006 * np.cos(5.0 * th - t_wall * 0.7)
        sdf = r - (glass_r + wobble)
        edge_w = 2.6 * (2.56 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Continuous rolling carousel (prev, cur, next visible simultaneously) ---
        cur_sec = int(math.ceil(rem))
        prev_sec = min(int(math.ceil(tot)), cur_sec + 1)
        next_sec = max(0, cur_sec - 1)
        sub = cur_sec - rem  # 0.0 -> 1.0 within current second
        # Smooth continuous scroll so digits glide like inspo_timer.mp4!
        scroll = sub ** 1.15 if cur_sec < 60 else (0.0 if sub < 0.55 else ((sub - 0.55) / 0.45) ** 2 * (3.0 - 2.0 * ((sub - 0.55) / 0.45)))

        prev_lbl = self._format_label(prev_sec) if cur_sec < int(math.ceil(tot)) and cur_sec < 60 else ""
        cur_lbl = self._format_label(cur_sec)
        next_lbl = self._format_label(next_sec) if cur_sec > 0 and cur_sec < 60 else ""
        strip = self._build_strip(prev_lbl, cur_lbl, next_lbl)

        # --- Strong spherical fisheye refraction warp (curves & stretches edge digits) ---
        rn = np.clip(r / glass_r, 0.0, 1.0)
        dome_warp = 1.0 + 1.45 * np.power(rn, 2.15)
        sx = (x / glass_r) * dome_warp
        sy = (y / glass_r) * (1.0 + 0.72 * np.power(rn, 2.25))

        # Slight upward curve at the rim so digits wrap across a real sphere
        y_bend = -0.18 * (x / glass_r) ** 2 * np.sign(y + 1e-4) * np.power(rn, 1.4)

        # Center slot is index 1 -> ux=1.5 is center of strip
        ux_base = 1.5 + sx * 0.62 + scroll
        uy_base = 0.5 + (sy + y_bend) * 0.48

        # Strong RGB chromatic aberration split across the curved glass
        ca_r = 0.018 + 0.088 * np.power(rn, 1.75)
        ca_y = 0.014 * np.power(rn, 2.0) * (y / glass_r)
        in_lens = rn < 0.99

        dr = np.where(in_lens, self._sample_strip(strip, ux_base - ca_r * 0.78, uy_base - ca_y), 0.0)
        dg = np.where(in_lens, self._sample_strip(strip, ux_base, uy_base), 0.0)
        db = np.where(in_lens, self._sample_strip(strip, ux_base + ca_r * 0.78, uy_base + ca_y), 0.0)

        # Soft melting fade at extreme rim so exiting digits dissolve into refraction
        edge_melt = np.clip(1.0 - np.power(np.maximum(0.0, rn - 0.80) / 0.22, 1.8), 0.0, 1.0)
        # Boost slightly near the rim so curved digits glow with chromatic fire
        rim_boost = 1.0 + 0.45 * np.exp(-(((rn - 0.82) / 0.14) ** 2))

        rgb = np.stack([dr, dg, db], axis=-1) * (edge_melt * rim_boost)[..., None]

        # --- Sculptural asymmetric glass caustic arcs (exact inspo_timer.mp4 vibe!) ---
        # Slowly orbiting light angles so the bubble feels alive and glossy
        d1 = t_wall * 0.18
        # Thick glowing lower-left amber/gold droplet with electric cyan core
        drop_cx = -0.56 + 0.03 * math.sin(t_wall * 1.1)
        drop_cy = 0.46 + 0.03 * math.cos(t_wall * 0.9)
        dx = (x - drop_cx) * 1.15
        dy = (y - drop_cy) * 0.88
        drop_r = np.sqrt(dx * dx + dy * dy)
        drop_outer = np.exp(-((drop_r / 0.20) ** 2.6))
        drop_mid = np.exp(-((drop_r / 0.125) ** 2.4))
        drop_core = np.exp(-((drop_r / 0.062) ** 2.2))

        # Thick asymmetric sweeping rainbow glass arcs hugging the right & upper-left rims
        ang_right = np.exp(-((np.sin((th - 0.18 - 0.08 * math.sin(d1)) * 0.5)) ** 2) / 0.18)
        ang_left = np.exp(-((np.sin((th - 2.65 + 0.08 * math.cos(d1)) * 0.5)) ** 2) / 0.24)
        ang_top = np.exp(-((np.sin((th + 1.85) * 0.5)) ** 2) / 0.22)

        arc_w_r = np.exp(-(((rn - 0.942) / 0.034) ** 2.0))
        arc_w_g = np.exp(-(((rn - 0.916) / 0.042) ** 2.0))
        arc_w_b = np.exp(-(((rn - 0.885) / 0.056) ** 2.0))

        # Second inner sweeping refraction ribbon on the right (like 00:00–00:07 of inspo_timer)
        inner_r = 0.78 + 0.14 * np.cos((th + 0.2) * 1.2)
        inner_arc = np.exp(-(((rn - inner_r) / 0.032) ** 2.0)) * np.exp(-((th - 0.05) ** 2) / 0.42) * 0.85

        caustic_r = (
            arc_w_r * (0.48 + 0.95 * ang_right + 0.82 * ang_left + 0.48 * ang_top)
            + inner_arc * 1.05
            + drop_outer * 1.25
        )
        caustic_g = (
            arc_w_g * (0.40 + 0.88 * ang_right + 0.72 * ang_left + 0.56 * ang_top)
            + inner_arc * 0.88
            + drop_mid * 1.15
        )
        caustic_b = (
            arc_w_b * (0.72 + 1.15 * ang_right + 0.88 * ang_left + 0.88 * ang_top)
            + inner_arc * 1.20
            + drop_core * 1.35
        )

        # Crisp thin outer specular edge separating the marble on ANY wallpaper
        spec_edge = np.exp(-(((rn - 0.975) / 0.015) ** 2.0)) * 0.48

        rgb[..., 0] = np.clip(rgb[..., 0] + caustic_r * 0.82 + spec_edge * 0.78, 0.0, 1.0)
        rgb[..., 1] = np.clip(rgb[..., 1] + caustic_g * 0.82 + spec_edge * 0.86, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] + caustic_b * 0.98 + spec_edge * 1.00, 0.0, 1.0)

        # Subtle outer progress sliver (gold -> cyan as time runs down)
        ang_norm = ((th + math.pi / 2.0) % (2.0 * math.pi)) / (2.0 * math.pi)
        prog_mask = np.clip((frac - ang_norm) * 90.0, 0.0, 1.0)
        prog_band = np.exp(-(((rn - 0.985) / 0.012) ** 2.0)) * prog_mask * 0.72
        rgb[..., 0] = np.clip(rgb[..., 0] + prog_band * 1.0, 0.0, 1.0)
        rgb[..., 1] = np.clip(rgb[..., 1] + prog_band * 0.78, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] + prog_band * 0.36, 0.0, 1.0)

        # Golden-white finish bloom at 0s
        if rem <= 0.15:
            bloom = np.exp(-((rn / 0.82) ** 2)) * 0.62
            rgb = np.clip(rgb + bloom[..., None] * np.array([1.0, 0.86, 0.56], dtype=np.float32), 0.0, 1.0)

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (outer_mask * 255.0).astype(np.uint8)
        return out
