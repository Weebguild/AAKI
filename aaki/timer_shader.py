"""Silky dark-field fisheye chromatic glass-lens timer shader matching inspo_timer.mp4.

Completely separate from aaki/orb_shader.py (which stays untouched).
Features:
  - Smooth, multi-layered optical glass caustics (razor filament + silky feathered glow)
  - Curved lower-left amber-gold/white/turquoise caustic droplet bent along the sphere rim
  - Seamless tapering right-side S-curve chromatic glass ribbon
  - True spherical fisheye barrel refraction with RGB chromatic aberration on scrolling digits
  - Physical reaction impulses: expand/cyan on +time, compress/amber on -time,
    freeze/dim on pause, wake-pulse on resume, rising heartbeat glow in final 5 seconds.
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


def _gauss(d: np.ndarray, sigma: float) -> np.ndarray:
    return np.exp(-0.5 * (d / max(sigma, 1e-4)) ** 2.0)


def _ang_diff(th: np.ndarray, center: float) -> np.ndarray:
    return np.arctan2(np.sin(th - center), np.cos(th - center))


class TimerLensShader:
    """Real-time HiDPI silky fisheye chromatic glass countdown renderer."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.26, 1.26, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

        self._font_big = _load_font(int(self.size * 0.43))
        self._font_med = _load_font(int(self.size * 0.29))
        self._font_sm = _load_font(int(self.size * 0.21))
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

    def _silky_caustic(
        self,
        rn: np.ndarray,
        radius: np.ndarray | float,
        mask: np.ndarray,
        width: float,
        ca_split: float,
        gain: float,
    ) -> np.ndarray:
        """Multi-layered optical glass caustic: crisp dispersed core + soft silky halo."""
        # Core RGB-dispersed razor filaments
        r_core = _gauss(rn - (radius + ca_split), width * 0.78)
        g_core = _gauss(rn - radius, width)
        b_core = _gauss(rn - (radius - ca_split), width * 1.12)
        # Soft silky chromatic bloom underneath (makes refractions feel photographic!)
        r_halo = _gauss(rn - (radius + ca_split * 1.25), width * 2.9) * 0.36
        g_halo = _gauss(rn - radius, width * 3.1) * 0.30
        b_halo = _gauss(rn - (radius - ca_split * 1.35), width * 3.5) * 0.44

        r_ch = (r_core * 1.18 + g_core * 0.52 + r_halo) * mask * gain
        g_ch = (g_core * 0.90 + r_core * 0.36 + b_core * 0.24 + g_halo) * mask * gain
        b_ch = (b_core * 1.26 + g_core * 0.42 + b_halo) * mask * gain
        return np.stack([r_ch, g_ch, b_ch], axis=-1)

    def render_rgba(
        self,
        remaining_s: float,
        total_s: float,
        t_wall: float,
        level: float = 0.0,
        paused: bool = False,
        impulse: float = 0.0,
        flash_kind: str = "",
        flash_amt: float = 0.0,
    ) -> np.ndarray:
        """Render one crisp HiDPI RGBA frame of the silky fisheye glass timer.

        `impulse`: elastic radius recoil (+ for added time / resume, - for subtracted time).
        `flash_kind`: 'add' (cyan-white), 'sub' (amber-orange), 'resume' (cool white).
        `flash_amt`: 0.0..1.0 flash decay.
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        rem = max(0.0, float(remaining_s))
        tot = max(1.0, float(total_s))
        frac = min(1.0, rem / tot)
        lvl = min(1.0, max(0.0, float(level)))
        fa = min(1.0, max(0.0, float(flash_amt)))

        # Rising urgency heartbeat during final 5 seconds (unless paused)
        urgency = 0.0
        beat = 0.0
        if not paused and 0.0 < rem <= 5.0:
            urgency = (5.0 - rem) / 5.0
            beat = max(0.0, math.sin(rem * math.pi * 2.0)) ** 3.0 * urgency

        # Physical sphere radius reacts to timer adjustments, voice, and urgency
        breath = 0.0 if paused else (0.008 * math.sin(t_wall * 1.25) + 0.022 * lvl + 0.032 * beat)
        glass_r = 0.925 + breath + float(impulse) * 0.11
        glass_r = max(0.76, min(1.08, glass_r))

        sdf = r - glass_r
        edge_w = 2.4 * (2.52 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Continuous rolling countdown carousel ---
        cur_sec = int(math.ceil(rem))
        prev_sec = min(int(math.ceil(tot)), cur_sec + 1)
        next_sec = max(0, cur_sec - 1)
        sub = cur_sec - rem
        if paused:
            scroll = 0.0
        elif cur_sec < 60:
            scroll = sub ** 1.05
        else:
            scroll = 0.0 if sub < 0.58 else ((sub - 0.58) / 0.42) ** 2 * (3.0 - 2.0 * ((sub - 0.58) / 0.42))

        prev_lbl = self._format_label(prev_sec) if cur_sec < int(math.ceil(tot)) and cur_sec < 60 else ""
        cur_lbl = self._format_label(cur_sec)
        next_lbl = self._format_label(next_sec) if cur_sec > 0 and cur_sec < 60 else ""
        strip = self._build_strip(prev_lbl, cur_lbl, next_lbl)

        # --- Smooth spherical fisheye refraction warp (curves digits around sphere) ---
        rn = np.clip(r / glass_r, 0.0, 1.0)
        xn = x / glass_r
        yn = y / glass_r

        warp_x = 1.0 + 1.48 * np.power(rn, 2.05)
        warp_y = 1.0 + 0.88 * np.power(rn, 2.15)
        tilt = -0.32 * xn * yn * np.power(rn, 0.85)
        sx = xn * warp_x
        sy = yn * warp_y + tilt

        ux = 1.5 + sx * 0.61 + scroll
        uy = 0.5 + sy * 0.49

        ca_d = 0.015 + 0.070 * np.power(rn, 1.72) + 0.018 * fa
        in_lens = rn < 0.98
        dr = np.where(in_lens, self._sample_strip(strip, ux - ca_d * 0.85, uy - ca_d * 0.12 * yn), 0.0)
        dg = np.where(in_lens, self._sample_strip(strip, ux, uy), 0.0)
        db = np.where(in_lens, self._sample_strip(strip, ux + ca_d * 0.85, uy + ca_d * 0.12 * yn), 0.0)

        edge_melt = np.clip(1.0 - np.power(np.maximum(0.0, rn - 0.84) / 0.16, 1.6), 0.0, 1.0)
        digit_dim = 0.68 if paused else (1.0 + 0.14 * beat)
        rgb = np.stack([dr, dg, db], axis=-1) * (edge_melt * digit_dim)[..., None]

        # --- Silky macro-optical glass refractions (seamless feathered arcs) ---
        motion = 0.0 if paused else t_wall
        drift = math.sin(motion * 0.50) * 0.055
        drift2 = math.cos(motion * 0.38) * 0.045
        energy = (0.58 if paused else (1.0 + 0.35 * beat + 0.20 * urgency))

        # 1. Sweeping upper-left silky chromatic rim arc (tapers smoothly at both ends)
        m_ul = _gauss(_ang_diff(th, -2.28 + drift), 0.72)
        c_ul = self._silky_caustic(rn, 0.935, m_ul, 0.022, 0.026, 0.92 * energy)

        # 2. Delicate upper-right grazing arc
        m_ur = _gauss(_ang_diff(th, -0.78 - drift2), 0.52)
        c_ur = self._silky_caustic(rn, 0.946, m_ur, 0.017, 0.021, 0.64 * energy)

        # 3. Signature right-side curved S-ribbon caustic (smoothly bent inward around digit!)
        m_r = _gauss(_ang_diff(th, 0.16 + drift2), 0.64)
        right_curve = 0.875 + 0.068 * np.cos(_ang_diff(th, 0.10) * 1.8)
        c_r = self._silky_caustic(rn, right_curve, m_r, 0.024, 0.030, 1.08 * energy)

        # 4. Lower-left soft curved rim arc
        m_ll = _gauss(_ang_diff(th, 2.38 - drift), 0.58)
        c_ll = self._silky_caustic(rn, 0.932, m_ll, 0.020, 0.024, 0.82 * energy)

        # 5. Subtle faint bottom-right curved glint (keeps bottom glossy obsidian black!)
        m_br = _gauss(_ang_diff(th, 0.96 + drift), 0.30)
        c_br = self._silky_caustic(rn, 0.952, m_br, 0.014, 0.019, 0.44 * energy)

        # 6. Signature curved lower-left caustic droplet (bent along inner sphere wall!)
        d_th_c = 2.48 + 0.03 * math.sin(motion * 0.85)
        d_rn_c = 0.72 + 0.015 * math.cos(motion * 0.72)
        d_ang = _ang_diff(th, d_th_c)
        d_rad_d = rn - d_rn_c
        # Polar coordinates curve the droplet naturally with the spherical glass rim!
        d_dist = np.sqrt((d_ang / 0.24) ** 2.0 + (d_rad_d / 0.135) ** 2.0)

        d_halo = np.exp(-0.5 * (d_dist / 1.05) ** 2.0)
        d_mid = np.exp(-0.5 * (d_dist / 0.68) ** 2.0)
        d_core = np.exp(-0.5 * (d_dist / 0.36) ** 2.0)

        drop_rgb = (
            d_halo[..., None] * np.array([1.0, 0.32, 0.04], dtype=np.float32) * 0.78
            + d_mid[..., None] * np.array([1.0, 0.86, 0.46], dtype=np.float32) * 0.72
            + d_core[..., None] * np.array([0.08, 0.94, 1.0], dtype=np.float32) * 1.18
        ) * energy

        # Silky continuous rim glow (gentle warmth shift as final seconds count down)
        base_rim = _gauss(rn - 0.972, 0.014) * (0.28 + 0.22 * urgency)
        base_rim_col = (
            (1.0 - urgency) * np.array([0.55, 0.78, 1.0], dtype=np.float32)
            + urgency * np.array([1.0, 0.46, 0.14], dtype=np.float32)
        )

        rgb = np.clip(rgb + c_ul + c_ur + c_r + c_ll + c_br + drop_rgb + base_rim[..., None] * base_rim_col, 0.0, 1.0)

        # Crisp physical reaction flash when user adds/subtracts time or resumes
        if fa > 0.01:
            if flash_kind == "add":
                f_col = np.array([0.36, 0.94, 1.0], dtype=np.float32)
            elif flash_kind == "sub":
                f_col = np.array([1.0, 0.48, 0.14], dtype=np.float32)
            else:
                f_col = np.array([0.85, 0.92, 1.0], dtype=np.float32)
            f_ring = _gauss(rn - (0.86 + 0.10 * (1.0 - fa)), 0.085) * fa * 0.85
            rgb = np.clip(rgb + f_ring[..., None] * f_col, 0.0, 1.0)

        # Subtle outer progress sliver (amber-gold)
        ang_norm = ((th + math.pi / 2.0) % (2.0 * math.pi)) / (2.0 * math.pi)
        prog_mask = np.clip((frac - ang_norm) * 90.0, 0.0, 1.0)
        prog_band = _gauss(rn - 0.990, 0.009) * prog_mask * (0.35 if paused else 0.62)
        rgb[..., 0] = np.clip(rgb[..., 0] + prog_band * 1.0, 0.0, 1.0)
        rgb[..., 1] = np.clip(rgb[..., 1] + prog_band * 0.74, 0.0, 1.0)
        rgb[..., 2] = np.clip(rgb[..., 2] + prog_band * 0.30, 0.0, 1.0)

        # Slight cool desaturation when paused (visibly frozen in time)
        if paused:
            luma = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2])[..., None]
            rgb = luma * 0.55 + rgb * 0.45

        # Golden-white finish bloom at 0s
        if rem <= 0.15:
            bloom = np.exp(-0.5 * (rn / 0.52) ** 2.0) * 0.68
            rgb = np.clip(rgb + bloom[..., None] * np.array([1.0, 0.86, 0.56], dtype=np.float32), 0.0, 1.0)

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (outer_mask * 255.0).astype(np.uint8)
        return out
