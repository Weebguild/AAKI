"""Scratch-built refractive crystal-sphere timer shader recreating inspo_timer.mp4.

Completely separate from aaki/orb_shader.py (which stays untouched).

Core optical insight from high-res inspection of inspo_timer.mp4:
  The glowing concentric rainbow halo IS the giant bold digit ITSELF refracting
  and folding around a thick spherical crystal lens!
  - One huge bold digit fills ~80% of the sphere height.
  - Real Snell-style radial refraction folds the digit's own edge pixels outward
    into thick sweeping cobalt -> cyan -> white -> yellow/amber -> red glass arcs.
  - Multi-tap spectral chromatic dispersion (7 wavelengths mapped to R/G/B) gives
    creamy, photographic, rainbow-split edges with ZERO harsh bands.
  - Soft optical bloom makes every curve glow inside a pitch-black crystal orb.
  - Supports physical reaction impulses (+time cyan expand, -time amber compress,
    pause frozen smoked glass, final-5s pulse) and smooth horizontal slide rolls.
"""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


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


# 5-band spectral weights (deep blue -> cyan -> green/white -> amber/yellow -> red)
# Produces photographic continuous chromatic dispersion instead of harsh 3-color RGB splits.
# Soft organic mineral-glass spectrum (refined, calm, never dull or neon-harsh)
_SPECTRAL_BANDS: list[tuple[float, tuple[float, float, float]]] = [
    (-1.00, (0.14, 0.28, 0.78)),   # twilight indigo-blue (innermost)
    (-0.48, (0.20, 0.68, 0.84)),   # sea-glass cerulean
    (0.00, (0.64, 0.84, 0.82)),    # soft pearl-aqua
    (0.48, (0.90, 0.74, 0.44)),    # warm champagne
    (1.00, (0.86, 0.36, 0.24)),    # muted coral-terracotta (outermost)
]


class TimerLensShader:
    """Real-time HiDPI refractive crystal-sphere countdown renderer."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        self._glass_r = 0.94

        lin = np.linspace(-1.12, 1.12, self.size, dtype=np.float32)
        x, y = np.meshgrid(lin, lin)
        r = np.sqrt(x * x + y * y) + 1e-6
        th = np.arctan2(y, x)
        rn = np.clip(r / self._glass_r, 0.0, 1.0)
        ux = x / r
        uy = y / r

        # Razor-clean circular sphere mask
        edge_w = 2.6 * (2.24 / self.size)
        sdf = r - self._glass_r
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)
        self._outer_mask = (outer_mask * 255.0).astype(np.uint8)
        self._rn = rn
        self._in_sphere = rn < 0.995

        # Precompute 2x-refracted lens UV tables for each spectral band:
        # 1. Primary magnified sphere surface (huge bold digit filling ~80% of sphere)
        # 2. Outer glass-wall fold-back reflection (creates the iconic concentric halo!)
        self._primary_maps: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        self._fold_maps: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []

        for disp_offset, col in _SPECTRAL_BANDS:
            # --- Primary convex lens warp ---
            # Mild magnification at center, sharp barrel bend near rim
            p_rad = rn * (0.92 + 0.14 * disp_offset * (rn ** 1.4))
            p_warp = np.sin(np.clip(p_rad, 0.0, 1.0) * (math.pi * 0.48)) / 0.995
            # Map normalized sphere coords -> digit texture coords [0..1]
            px = 0.5 + ux * p_warp * 0.44
            py = 0.5 + uy * p_warp * 0.44
            self._primary_maps.append((px.astype(np.float32), py.astype(np.float32), np.array(col, dtype=np.float32)))

            # --- Outer spherical glass-wall fold-back (Snell total internal reflection) ---
            # Wide spectral dispersion so cobalt/cyan/yellow/red separate cleanly instead of summing to white!
            f_rn = 0.89 - np.abs(rn - 0.75) * 1.55 + disp_offset * 0.115
            f_rn = np.clip(f_rn, 0.0, 1.0)
            fx = 0.5 + ux * f_rn * 0.39
            fy = 0.5 + uy * f_rn * 0.39
            self._fold_maps.append((fx.astype(np.float32), fy.astype(np.float32), np.array(col, dtype=np.float32)))

        # Jewel-sharp concentric outer crystal prism rings (vivid blue inner -> cyan -> yellow -> red outer)
        ring_w = 0.013
        ring_rgb = np.zeros((self.size, self.size, 3), dtype=np.float32)
        for disp_offset, col in _SPECTRAL_BANDS:
            r_pos = 0.942 + disp_offset * 0.030
            band1 = np.exp(-0.5 * ((rn - r_pos) / ring_w) ** 2.0) * 0.62
            band2 = np.exp(-0.5 * ((rn - (0.865 + disp_offset * 0.026)) / (ring_w * 1.3)) ** 2.0) * 0.34
            ring_rgb += (band1 + band2)[..., None] * np.array(col, dtype=np.float32)
        self._ring_rgb = np.clip(ring_rgb, 0.0, 1.0) * outer_mask[..., None]

        # Precompute ring thickness mask for refraction fold-back (strongest in outer half of sphere)
        self._fold_weight = (
            np.clip((rn - 0.42) / 0.28, 0.0, 1.0)
            * np.clip(1.0 - np.maximum(0.0, rn - 0.95) / 0.06, 0.0, 1.0)
        ).astype(np.float32)
        self._fold_weight = self._fold_weight * self._fold_weight * (3.0 - 2.0 * self._fold_weight)

        # Progress arc & flash masks
        self._ang_norm = (((th + math.pi / 2.0) % (2.0 * math.pi)) / (2.0 * math.pi)).astype(np.float32)
        self._prog_ring = np.exp(-0.5 * ((rn - 0.985) / 0.011) ** 2.0).astype(np.float32)
        self._flash_ring = np.exp(-0.5 * ((rn - 0.86) / 0.095) ** 2.0).astype(np.float32)
        self._bloom_mask = np.exp(-0.5 * (rn / 0.58) ** 2.0).astype(np.float32)

        # Digit texture cache
        self._tex_size = 256
        self._font_big = _load_font(int(self._tex_size * 0.72))
        self._font_med = _load_font(int(self._tex_size * 0.48))
        self._font_sm = _load_font(int(self._tex_size * 0.31))
        # Precompute angular coordinates for dynamic orbiting caustic light sweeps
        self._th = th.astype(np.float32)
        self._ring_rgb_base = self._ring_rgb.copy()
        self._digit_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        self._last_sec: int | None = None
        self._tick_at: float = -10.0

    def _format_label(self, sec: int) -> str:
        sec = max(0, int(sec))
        if sec >= 60:
            m, s = divmod(sec, 60)
            return f"{m}:{s:02d}"
        return str(sec)

    def _get_digit_textures(self, label: str) -> tuple[np.ndarray, np.ndarray]:
        """Return (sharp_float32, soft_glow_float32) normalized textures for `label`."""
        cached = self._digit_cache.get(label)
        if cached is not None:
            return cached

        sz = self._tex_size
        img = Image.new("L", (sz, sz), 0)
        draw = ImageDraw.Draw(img)
        if len(label) <= 1:
            font = self._font_big
        elif len(label) == 2:
            font = self._font_med
        else:
            font = self._font_sm

        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = (sz - tw) / 2.0 - bbox[0]
        ty = (sz - th) / 2.0 - bbox[1]
        draw.text((tx, ty), label, fill=255, font=font)

        # Tighter optical bloom keeps spectral bands razor-vivid instead of washing to white
        sharp = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=0.8)), dtype=np.float32) / 255.0
        glow = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=5.2)), dtype=np.float32) / 255.0

        # Keep cache small
        if len(self._digit_cache) > 80:
            self._digit_cache.clear()
        self._digit_cache[label] = (sharp, glow)
        return sharp, glow

    def _sample(self, tex: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
        sz = self._tex_size
        valid = (px >= 0.0) & (px < 1.0) & (py >= 0.0) & (py < 1.0)
        ix = np.clip((px * sz).astype(np.int32), 0, sz - 1)
        iy = np.clip((py * sz).astype(np.int32), 0, sz - 1)
        return np.where(valid, tex[iy, ix], 0.0)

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
        rem = max(0.0, float(remaining_s))
        tot = max(1.0, float(total_s))
        frac = min(1.0, rem / tot)
        fa = min(1.0, max(0.0, float(flash_amt)))

        cur_sec = int(math.ceil(rem))
        label = self._format_label(cur_sec)
        sharp, glow = self._get_digit_textures(label)

        # Trigger a crisp physical optical shockwave on every second tick (unless paused)
        if not paused and self._last_sec is not None and cur_sec != self._last_sec:
            self._tick_at = t_wall
        self._last_sec = cur_sec
        tick_age = max(0.0, t_wall - self._tick_at) if not paused else 99.0
        tick_pulse = math.exp(-tick_age * 4.8) if tick_age < 1.2 else 0.0
        tick_wave_r = 0.30 + min(0.80, tick_age * 1.15)
        tick_wave = (
            np.exp(-0.5 * ((self._rn - tick_wave_r) / 0.072) ** 2.0) * tick_pulse * 0.48
            if tick_pulse > 0.02
            else 0.0
        )

        # Subtle horizontal optical transition during last 0.25s of each second (0 always dead center)
        sub = cur_sec - rem
        shift_x = 0.0
        if not paused and rem > 0.15:
            if sub > 0.72:
                u = (sub - 0.72) / 0.28
                shift_x = u * u * 0.22
            elif sub < 0.20:
                u = 1.0 - (sub / 0.20)
                shift_x = -(u * u * 0.22)

        # Dynamic per-digit zoom-in spring (starts recessed in core, zooms into lens focus!)
        if paused:
            digit_zoom = 1.0
        else:
            # Smooth elastic zoom-in across the first 0.55s of each second, plus gentle swell before exit
            if tick_age < 0.55:
                u = tick_age / 0.55
                # Ease-out back overshoot (0.76 -> 1.05 -> 1.00)
                c1 = 1.70158
                c3 = c1 + 1.0
                eased = 1.0 + c3 * ((u - 1.0) ** 3) + c1 * ((u - 1.0) ** 2)
                digit_zoom = 0.76 + 0.24 * eased
            else:
                # Subtle organic breathing zoom forward as the second counts down
                digit_zoom = 1.0 + 0.045 * max(0.0, sub - 0.50)

        inv_z = 1.0 / max(0.55, digit_zoom)

        # Organic molten-glass light-bending displacement (smooth flowing lens refraction!)
        motion = 0.0 if paused else t_wall
        orbit = 0.55 + 0.45 * np.sin(2.0 * self._th - motion * 1.85)
        orbit2 = 0.62 + 0.38 * np.cos(3.0 * self._th + motion * 1.35)
        dyn_gain = 0.58 if paused else (1.0 + 0.32 * tick_pulse + 0.18 * min(1.0, float(level)))
        rn = self._rn
        bend_env = np.power(rn, 1.35) * (0.022 + 0.028 * tick_pulse) if not paused else 0.0
        bend_x = bend_env * np.sin(3.4 * rn * np.cos(self._th) + motion * 1.9 + 1.8 * np.sin(self._th * 2.0))
        bend_y = bend_env * np.cos(3.2 * rn * np.sin(self._th) - motion * 1.6 + 1.6 * np.cos(self._th * 2.0))
        swirl_x = (0.024 * math.sin(motion * 2.0) if not paused else 0.0) + bend_x
        swirl_y = (0.020 * math.cos(motion * 1.6) if not paused else 0.0) + bend_y

        # Accumulate 5-band spectral refraction from BOTH the zooming digit & bending glass fold-back!
        rgb = np.zeros((self.size, self.size, 3), dtype=np.float32)
        fw = self._fold_weight * (0.72 + 0.52 * orbit)

        for (px, py, col), (fx, fy, _) in zip(self._primary_maps, self._fold_maps):
            # Apply zoom-in + organic lens bend around texture center (0.5, 0.5)
            zpx = 0.5 + (px + shift_x - 0.5) * inv_z + bend_x * 0.65
            zpy = 0.5 + (py - 0.5) * inv_z + bend_y * 0.65
            s_val = self._sample(sharp, zpx, zpy)
            g_val = self._sample(glow, zpx, zpy)
            # Fold-back halo expands outward slightly more as the digit zooms toward the glass wall!
            fold_z = 0.5 + (fx + shift_x * 0.5 - 0.5) * (0.94 + 0.14 * (inv_z - 1.0)) + swirl_x
            fold_zy = 0.5 + (fy - 0.5) * (0.94 + 0.14 * (inv_z - 1.0)) + swirl_y
            f_val = self._sample(glow, fold_z, fold_zy) * fw * (1.24 + 0.48 * tick_pulse)
            intensity = (s_val * 0.24 + g_val * 0.22 + f_val * 0.66) * dyn_gain
            rgb += intensity[..., None] * col

        # Add concentric crystal prism rim ring with live rotating shimmer
        c_px, c_py, _ = self._primary_maps[2]
        zcx = 0.5 + (c_px + shift_x - 0.5) * inv_z + bend_x * 0.45
        zcy = 0.5 + (c_py - 0.5) * inv_z + bend_y * 0.45
        ring_mod = (0.42 + 0.58 * orbit2) * (0.58 + 0.42 * np.clip(self._sample(glow, zcx, zcy) * 2.0, 0.0, 1.0))
        rgb += self._ring_rgb_base * ring_mod[..., None] * (0.92 + 0.48 * tick_pulse)

        # Soft organic tick shockwave tint
        if isinstance(tick_wave, np.ndarray):
            rgb[..., 0] += tick_wave * 0.46
            rgb[..., 1] += tick_wave * 0.72
            rgb[..., 2] += tick_wave * 0.84

        # Balanced organic saturation (alive & chromatic without neon harshness)
        luma = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2])[..., None]
        rgb = np.clip(luma + (rgb - luma) * 1.18, 0.0, 1.0)
        rgb = np.power(rgb, 1.12)

        # Crisp warm-white core right in the center of the zooming digit
        core_white = self._sample(sharp, zcx, zcy)
        rgb = np.clip(rgb + (core_white ** 1.15)[..., None] * (0.90 + 0.12 * tick_pulse), 0.0, 1.0)

        # Urgency pulse in final 5 seconds
        urgency = 0.0
        beat = 0.0
        if not paused and 0.0 < rem <= 5.0:
            urgency = (5.0 - rem) / 5.0
            beat = max(0.0, math.sin(rem * math.pi * 2.0)) ** 3.0 * urgency
        if beat > 0.01:
            rgb *= 1.0 + 0.28 * beat

        # Subtle outer progress sliver (amber-gold)
        prog = np.clip((frac - self._ang_norm) * 90.0, 0.0, 1.0) * self._prog_ring * (0.30 if paused else 0.55)
        rgb[..., 0] += prog * 1.0
        rgb[..., 1] += prog * 0.72
        rgb[..., 2] += prog * 0.24

        # Physical reaction flash (+time cyan, -time amber, resume cool white)
        if fa > 0.01:
            if flash_kind == "add":
                fr, fg, fb = 0.28, 0.92, 1.0
            elif flash_kind == "sub":
                fr, fg, fb = 1.0, 0.46, 0.12
            else:
                fr, fg, fb = 0.85, 0.92, 1.0
            fl = self._flash_ring * fa * 0.85
            rgb[..., 0] += fl * fr
            rgb[..., 1] += fl * fg
            rgb[..., 2] += fl * fb

        if rem <= 0.15:
            bl = self._bloom_mask * 0.68
            rgb[..., 0] += bl * 1.0
            rgb[..., 1] += bl * 0.88
            rgb[..., 2] += bl * 0.56

        if paused:
            luma = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
            rgb[..., 0] = luma * 0.58 + rgb[..., 0] * 0.42
            rgb[..., 1] = luma * 0.58 + rgb[..., 1] * 0.42
            rgb[..., 2] = luma * 0.58 + rgb[..., 2] * 0.42

        np.clip(rgb, 0.0, 1.0, out=rgb)
        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = self._outer_mask
        return out
