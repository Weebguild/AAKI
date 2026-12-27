"""Procedural fisheye chromatic glass-lens timer shader inspired by inspo_timer.mp4.

Completely separate from aaki/orb_shader.py (which stays untouched).
Renders a pitch-black hollow crystal sphere with curved RGB-dispersed glass rim
reflections and bold white countdown digits rolling horizontally through a real
spherical fisheye lens warp with chromatic aberration.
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
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

        self._font_big = _load_font(int(self.size * 0.42))
        self._font_med = _load_font(int(self.size * 0.28))
        self._font_sm = _load_font(int(self.size * 0.21))
        self._strip_cache_key: tuple[str, str] | None = None
        self._strip_arr: np.ndarray | None = None

    def _format_label(self, sec: int) -> str:
        sec = max(0, int(sec))
        if sec >= 60:
            m, s = divmod(sec, 60)
            return f"{m}:{s:02d}"
        return str(sec)

    def _build_strip(self, cur_label: str, next_label: str) -> np.ndarray:
        """Render a crisp 2-slot horizontal strip [cur_label | next_label] as float32 (H, W)."""
        key = (cur_label, next_label)
        if self._strip_cache_key == key and self._strip_arr is not None:
            return self._strip_arr

        slot_w = self.size
        h = self.size
        strip = Image.new("L", (slot_w * 2, h), 0)
        draw = ImageDraw.Draw(strip)

        def pick_font(lbl: str):
            if len(lbl) <= 1:
                return self._font_big
            if len(lbl) == 2:
                return self._font_med
            return self._font_sm

        for idx, lbl in enumerate((cur_label, next_label)):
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
        """Bilinear sample strip given normalized coordinates ux in [0, 2], uy in [0, 1]."""
        h, w = strip.shape
        valid = (ux >= 0.0) & (ux <= 2.0) & (uy >= 0.0) & (uy <= 1.0)
        px = np.clip(ux * (w / 2.0), 0.0, w - 1.001)
        py = np.clip(uy * h, 0.0, h - 1.001)
        x0 = px.astype(np.int32)
        y0 = py.astype(np.int32)
        fx = px - x0
        fy = py - y0
        x1 = np.minimum(x0 + 1, w - 1)
        y1 = np.minimum(y0 + 1, h - 1)
        c00 = strip[y0, x0]
        c10 = strip[y0, x1]
        c01 = strip[y1, x0]
        c11 = strip[y1, x1]
        val = (
            c00 * (1.0 - fx) * (1.0 - fy)
            + c10 * fx * (1.0 - fy)
            + c01 * (1.0 - fx) * fy
            + c11 * fx * fy
        )
        return np.where(valid, val, 0.0)

    def render_rgba(
        self,
        remaining_s: float,
        total_s: float,
        t_wall: float,
        level: float = 0.0,
    ) -> np.ndarray:
        """Render one crisp HiDPI RGBA frame of the fisheye chromatic glass timer."""
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        rem = max(0.0, float(remaining_s))
        tot = max(1.0, float(total_s))
        frac = min(1.0, rem / tot)
        lvl = min(1.0, max(0.0, float(level)))

        # Crisp hollow glass sphere
        glass_r = 0.92 + 0.012 * math.sin(t_wall * 1.4) + 0.03 * lvl
        sdf = r - glass_r
        edge_w = 2.6 * (2.64 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Horizontal scrolling countdown carousel ---
        cur_sec = int(math.ceil(rem))
        next_sec = max(0, cur_sec - 1)
        sub = cur_sec - rem  # 0.0 -> 1.0 within current second
        # Smooth slide across the last 0.42s of each second (holds crisp upright in center!)
        if sub < 0.58:
            scroll = 0.0
        else:
            u = (sub - 0.58) / 0.42
            scroll = u * u * (3.0 - 2.0 * u)

        strip = self._build_strip(self._format_label(cur_sec), self._format_label(next_sec))

        # --- Real spherical fisheye lens refraction warp ---
        rn = np.clip(r / glass_r, 0.0, 1.0)
        # Barrel curve stretches digits organically near the glass edge (like inspo_timer!)
        warp = 1.0 + 1.05 * np.power(rn, 2.35)
        sx = (x / glass_r) * warp
        sy = (y / glass_r) * (1.0 + 0.55 * np.power(rn, 2.4))

        # RGB chromatic aberration offset (stronger toward rim)
        ca = 0.022 + 0.068 * np.power(rn, 1.9)
        ux_r = 0.5 + sx * (0.48 - ca * 0.65) + scroll
        ux_g = 0.5 + sx * 0.48 + scroll
        ux_b = 0.5 + sx * (0.48 + ca * 0.65) + scroll
        uy_base = 0.5 + sy * 0.48

        in_lens = (np.abs(sy) < 1.1) & (rn < 0.99)
        dr = np.where(in_lens, self._sample_strip(strip, ux_r, uy_base - ca * 0.08 * (y / glass_r)), 0.0)
        dg = np.where(in_lens, self._sample_strip(strip, ux_g, uy_base), 0.0)
        db = np.where(in_lens, self._sample_strip(strip, ux_b, uy_base + ca * 0.08 * (y / glass_r)), 0.0)

        # Pitch-black hollow glass interior
        rgb = np.stack([dr, dg, db], axis=-1)

        # Warm amber/orange tint on left chromatic fringe, cool cyan on right
        rgb[..., 0] = np.clip(rgb[..., 0] * 1.08, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] * 1.06, 0.0, 1.0)

        # --- Curved prismatic glass rim reflections (matching inspo_timer.mp4!) ---
        rim_outer = np.exp(-(((rn - 0.945) / 0.036) ** 2.0))
        rim_mid = np.exp(-(((rn - 0.905) / 0.048) ** 2.0))

        # Left caustic amber-cyan droplet reflection
        droplet_ang = np.exp(-((th - 2.55) ** 2) / 0.16)
        droplet_rad = np.exp(-(((rn - 0.72) / 0.11) ** 2.0))
        droplet_core = np.exp(-(((rn - 0.72) / 0.055) ** 2.0)) * np.exp(-((th - 2.55) ** 2) / 0.06)

        # Right curved rainbow arc
        right_arc = np.exp(-((th + 0.12) ** 2) / 0.42) * rim_mid
        top_arc = np.exp(-((th + 1.95) ** 2) / 0.55) * rim_outer

        # Amber / orange / cyan / cobalt glass spectrum
        r_r = (
            np.exp(-(((rn - 0.958) / 0.026) ** 2.0)) * (0.65 + 0.65 * right_arc + 0.45 * top_arc)
            + droplet_ang * droplet_rad * 1.15
        )
        r_g = (
            np.exp(-(((rn - 0.935) / 0.030) ** 2.0)) * (0.55 + 0.65 * right_arc + 0.48 * top_arc)
            + droplet_ang * droplet_rad * 0.78
            + droplet_core * 0.85
        )
        r_b = (
            np.exp(-(((rn - 0.912) / 0.042) ** 2.0)) * (0.85 + 0.75 * right_arc + 0.72 * top_arc)
            + droplet_core * 1.15
        )

        # Subtle progress arc hugging the very outer edge of the glass bubble
        # Starts at top (-pi/2) and sweeps clockwise as time remains
        ang_norm = ((th + math.pi / 2.0) % (2.0 * math.pi)) / (2.0 * math.pi)
        prog_mask = np.clip((frac - ang_norm) * 90.0, 0.0, 1.0)
        prog_band = np.exp(-(((rn - 0.985) / 0.015) ** 2.0)) * prog_mask * 0.65

        rgb[..., 0] = np.clip(rgb[..., 0] + r_r * 0.78 + prog_band * 0.95, 0.0, 1.0)
        rgb[..., 1] = np.clip(rgb[..., 1] + r_g * 0.76 + prog_band * 0.80, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] + r_b * 0.92 + prog_band * 0.55, 0.0, 1.0)

        # Golden-white finish bloom at 0s
        if rem <= 0.15:
            bloom = np.exp(-((rn / 0.85) ** 2)) * 0.55
            rgb = np.clip(rgb + bloom[..., None] * np.array([1.0, 0.86, 0.58], dtype=np.float32), 0.0, 1.0)

        # Crisp hollow bubble alpha: pure glossy black marble with razor edge
        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (outer_mask * 255.0).astype(np.uint8)
        return out
