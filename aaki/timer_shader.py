"""Macro-optical fisheye chromatic glass-lens timer shader matching inspo_timer.mp4.

Completely separate from aaki/orb_shader.py (which stays untouched).
Models real asymmetric dark-field glass refraction:
  - Pitch-black hollow crystal sphere with deep dark gaps between highlights
  - Segmented, sweeping prismatic rim arcs (cobalt/cyan inner -> white core -> orange/red outer)
  - Right-side sculptural curved caustic crescent
  - Signature lower-left caustic droplet (orange-gold shell -> white ring -> electric cyan core)
  - Bold white countdown digits rolling continuously with strong spherical fisheye warp & RGB fringes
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
    """Real-time HiDPI macro-optical fisheye chromatic glass countdown renderer."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.26, 1.26, self.size, dtype=np.float32)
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
        key = (prev_lbl, cur_lbl, next_lbl)
        if self._strip_cache_key == key and self._strip_arr is not None:
            return self._strip_arr

        slot_w = int(self.size * 0.50)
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

    @staticmethod
    def _ang_gauss(th: np.ndarray, center: float, width: float) -> np.ndarray:
        d = np.arctan2(np.sin(th - center), np.cos(th - center))
        return np.exp(-((d / width) ** 2.0))

    def _dispersed_arc(
        self,
        rn: np.ndarray,
        th: np.ndarray,
        radius: float,
        thickness: float,
        center_ang: float,
        arc_width: float,
        ca_split: float,
        gain: float,
    ) -> np.ndarray:
        """Render a crisp dark-field RGB-dispersed glass caustic arc."""
        amask = self._ang_gauss(th, center_ang, arc_width)
        ar = np.exp(-(((rn - (radius + ca_split)) / (thickness * 0.72)) ** 2.0)) * amask
        ag = np.exp(-(((rn - radius) / thickness) ** 2.0)) * amask
        ab = np.exp(-(((rn - (radius - ca_split)) / (thickness * 1.15)) ** 2.0)) * amask
        # Rich optical white-hot core + fiery orange/red outer + electric cobalt/cyan inner
        r_ch = (ar * 1.25 + ag * 0.72) * gain
        g_ch = (ag * 0.95 + ar * 0.42 + ab * 0.25) * gain
        b_ch = (ab * 1.30 + ag * 0.52) * gain
        return np.stack([r_ch, g_ch, b_ch], axis=-1)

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

        glass_r = 0.94 + 0.008 * math.sin(t_wall * 1.3) + 0.022 * lvl
        sdf = r - glass_r
        edge_w = 2.4 * (2.52 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Continuous rolling carousel (curved neighbors visible inside sphere) ---
        cur_sec = int(math.ceil(rem))
        prev_sec = min(int(math.ceil(tot)), cur_sec + 1)
        next_sec = max(0, cur_sec - 1)
        sub = cur_sec - rem
        if cur_sec < 60:
            scroll = sub ** 1.08
        else:
            scroll = 0.0 if sub < 0.58 else ((sub - 0.58) / 0.42) ** 2 * (3.0 - 2.0 * ((sub - 0.58) / 0.42))

        prev_lbl = self._format_label(prev_sec) if cur_sec < int(math.ceil(tot)) and cur_sec < 60 else ""
        cur_lbl = self._format_label(cur_sec)
        next_lbl = self._format_label(next_sec) if cur_sec > 0 and cur_sec < 60 else ""
        strip = self._build_strip(prev_lbl, cur_lbl, next_lbl)

        # --- Strong macro fisheye refraction + vertical sphere curvature ---
        rn = np.clip(r / glass_r, 0.0, 1.0)
        xn = x / glass_r
        yn = y / glass_r

        # Heavy barrel stretch near the rim melts digits around the glass wall
        warp_x = 1.0 + 1.55 * np.power(rn, 2.0)
        warp_y = 1.0 + 0.90 * np.power(rn, 2.1)
        # Curvature tilt: digits lean outward like printed behind a curved crystal lens
        tilt = -0.34 * xn * yn * np.power(rn, 0.85)
        sx = xn * warp_x
        sy = yn * warp_y + tilt

        ux = 1.5 + sx * 0.62 + scroll
        uy = 0.5 + sy * 0.50

        # Real RGB chromatic aberration on the digits (amber-red left, icy cyan right)
        ca_d = 0.014 + 0.072 * np.power(rn, 1.7)
        in_lens = rn < 0.975
        dr = np.where(in_lens, self._sample_strip(strip, ux - ca_d * 0.85, uy - ca_d * 0.14 * yn), 0.0)
        dg = np.where(in_lens, self._sample_strip(strip, ux, uy), 0.0)
        db = np.where(in_lens, self._sample_strip(strip, ux + ca_d * 0.85, uy + ca_d * 0.14 * yn), 0.0)

        # Slight lens fade only at the very outer wall
        edge_melt = np.clip(1.0 - np.power(np.maximum(0.0, rn - 0.86) / 0.14, 1.6), 0.0, 1.0)
        rgb = np.stack([dr, dg, db], axis=-1) * edge_melt[..., None]

        # --- Asymmetric dark-field glass refractions (pure black gaps between arcs!) ---
        drift = math.sin(t_wall * 0.55) * 0.06
        drift2 = math.cos(t_wall * 0.42) * 0.05

        # 1. Upper-left sweeping glass crescent (crisp white/cyan inside, orange/red outside)
        arc_ul = self._dispersed_arc(rn, th, 0.935, 0.024, -2.25 + drift, 0.88, 0.028, 0.95)
        # 2. Upper-right thin razor arc
        arc_ur = self._dispersed_arc(rn, th, 0.945, 0.018, -0.78 - drift2, 0.56, 0.022, 0.72)
        # 3. Bold right-edge sculpted curved caustic band (signature inspo_timer highlight!)
        right_r = 0.865 + 0.075 * np.cos((th - 0.10) * 1.9)
        arc_r = self._dispersed_arc(rn, th, right_r, 0.026, 0.18 + drift2, 0.74, 0.032, 1.15)
        # 4. Left lower rim curved prism arc
        arc_ll = self._dispersed_arc(rn, th, 0.932, 0.022, 2.38 - drift, 0.62, 0.026, 0.88)
        # 5. Subtle faint bottom-right grazing glint (leaves bottom center pure glossy black!)
        arc_br = self._dispersed_arc(rn, th, 0.952, 0.014, 0.95 + drift, 0.34, 0.020, 0.48)

        # 6. Signature lower-left caustic droplet:
        #    fiery orange-gold shell -> bright warm-white ring -> vivid electric cyan center dot!
        dcx = -0.54 + 0.025 * math.sin(t_wall * 1.05)
        dcy = 0.38 + 0.025 * math.cos(t_wall * 0.85)
        ddx = (x - dcx) * 1.18
        ddy = (y - dcy) * 0.84
        # Slight organic teardrop pinch pointing up-left
        ang_d = np.arctan2(ddy, ddx)
        d_rad = np.sqrt(ddx * ddx + ddy * ddy) * (1.0 - 0.10 * np.cos(ang_d + 2.2))

        d_shell = np.exp(-((d_rad / 0.19) ** 3.0))
        d_ring = np.exp(-(((d_rad - 0.095) / 0.036) ** 2.0))
        d_core = np.exp(-((d_rad / 0.056) ** 2.4))

        # Orange-red outer flame -> bright white/yellow ring -> crisp turquoise/cyan dot
        drop_rgb = (
            d_shell[..., None] * np.array([1.0, 0.28, 0.04], dtype=np.float32) * 0.95
            + d_ring[..., None] * np.array([1.0, 0.82, 0.38], dtype=np.float32) * 0.85
            + d_core[..., None] * np.array([0.08, 0.95, 1.0], dtype=np.float32) * 1.25
        )
        # Keep bright core crisp without turning white-out
        drop_rgb = drop_rgb * np.clip(1.0 - np.maximum(0.0, rn - 0.90) * 8.0, 0.0, 1.0)[..., None]

        # Inner curved lens reflection line running beside the exiting right digit
        inner_sw = self._ang_gauss(th, 0.06, 0.52)
        inner_rad = 0.72 + 0.18 * np.abs(np.sin(th * 1.6))
        inner_r = np.exp(-(((rn - (inner_rad + 0.018)) / 0.018) ** 2.0)) * inner_sw
        inner_g = np.exp(-(((rn - inner_rad) / 0.022) ** 2.0)) * inner_sw
        inner_b = np.exp(-(((rn - (inner_rad - 0.022)) / 0.028) ** 2.0)) * inner_sw
        inner_arc = np.stack([inner_r * 1.05, inner_g * 0.92, inner_b * 1.35], axis=-1) * 0.78

        refractions = arc_ul + arc_ur + arc_r + arc_ll + arc_br + drop_rgb + inner_arc
        rgb = np.clip(rgb + refractions, 0.0, 1.0)

        # Ultra-thin razor glass silhouette highlight (pure optical contrast on white wallpapers)
        hair = np.exp(-(((rn - 0.985) / 0.010) ** 2.0)) * 0.38
        rgb = np.clip(rgb + hair[..., None] * np.array([0.75, 0.84, 1.0], dtype=np.float32), 0.0, 1.0)

        # Subtle outer progress hairline (amber-gold)
        ang_norm = ((th + math.pi / 2.0) % (2.0 * math.pi)) / (2.0 * math.pi)
        prog_mask = np.clip((frac - ang_norm) * 90.0, 0.0, 1.0)
        prog_band = np.exp(-(((rn - 0.992) / 0.010) ** 2.0)) * prog_mask * 0.58
        rgb[..., 0] = np.clip(rgb[..., 0] + prog_band * 1.0, 0.0, 1.0)
        rgb[..., 1] = np.clip(rgb[..., 1] + prog_band * 0.72, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] + prog_band * 0.28, 0.0, 1.0)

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
