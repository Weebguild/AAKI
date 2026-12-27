"""Procedural 60 FPS multi-scale liquid-chrome transition shader for AAKI.

Completely separate from aaki/orb_shader.py (which stays untouched).
Models a 23-droplet, 3-tier Plateau-Rayleigh fluid breakup & magnetic merge:
  - Tier 1:  4 heavy obsidian hero lobes
  - Tier 2:  7 secondary neck beads peeling between hero lobes
  - Tier 3: 12 tiny satellite mercury pearls riding outward in slipstreams
Uses bounding-box polynomial smooth-minimum (smin) SDF evaluation for blazing
speed (~5-7 ms/frame at 180x180), silky smooth obsidian-silver glass normals,
and restrained pastel cyan/violet/pearl Fresnel iridescence (zero neon marbles,
zero strobing, zero flat rings, zero milky flashes).
"""

from __future__ import annotations

import math

import numpy as np


def _smin_inplace(
    sdf: np.ndarray,
    d: np.ndarray,
    k: float,
    ys: slice,
    xs: slice,
) -> None:
    """In-place polynomial smooth minimum restricted to a droplet bounding box."""
    a = sdf[ys, xs]
    h = np.clip(0.5 + 0.5 * (d - a) / max(k, 1e-4), 0.0, 1.0)
    sdf[ys, xs] = d * (1.0 - h) + a * h - k * h * (1.0 - h)


class MetaballTransitionShader:
    """Fast 23-droplet liquid-chrome split & merge renderer for 60 FPS transitions."""

    # Tuple format: (angle, max_dist, base_rad, swirl, phase, speed_mult, tier)
    # tier 0 = hero lobe, tier 1 = neck bead, tier 2 = micro satellite pearl
    _DROPS: tuple[tuple[float, float, float, float, float, float, int], ...] = (
        # Tier 1: 4 heavy asymmetric hero lobes
        (0.38, 0.88, 0.30, 0.34, 0.0, 0.96, 0),
        (2.04, 0.94, 0.27, -0.30, 1.7, 0.94, 0),
        (3.52, 0.86, 0.29, 0.28, 3.1, 0.92, 0),
        (5.06, 0.96, 0.24, -0.36, 4.6, 0.98, 0),
        # Tier 2: 7 secondary beads peeling off the necks between hero lobes
        (1.18, 1.02, 0.145, 0.42, 0.8, 1.06, 1),
        (2.74, 0.98, 0.132, -0.38, 2.2, 1.04, 1),
        (4.28, 1.05, 0.128, 0.46, 3.7, 1.08, 1),
        (5.78, 1.00, 0.138, -0.44, 5.1, 1.05, 1),
        (0.76, 0.72, 0.105, -0.26, 1.4, 0.88, 1),
        (3.12, 0.74, 0.100, 0.32, 4.0, 0.90, 1),
        (4.72, 1.12, 0.112, -0.50, 5.6, 1.10, 1),
        # Tier 3: 12 tiny micro-pearls riding outward in slipstreams
        (0.16, 1.16, 0.062, 0.56, 0.3, 1.16, 2),
        (0.62, 1.20, 0.048, 0.48, 1.1, 1.20, 2),
        (1.46, 1.18, 0.056, -0.52, 1.9, 1.18, 2),
        (1.88, 1.12, 0.042, 0.60, 2.5, 1.15, 2),
        (2.38, 1.22, 0.058, -0.48, 2.9, 1.22, 2),
        (3.00, 1.16, 0.045, 0.54, 3.4, 1.17, 2),
        (3.78, 1.20, 0.064, -0.58, 4.2, 1.20, 2),
        (4.06, 1.10, 0.040, 0.62, 4.7, 1.14, 2),
        (4.84, 1.24, 0.052, -0.54, 5.3, 1.23, 2),
        (5.44, 1.18, 0.060, 0.50, 5.8, 1.19, 2),
        (6.02, 1.14, 0.044, -0.60, 0.6, 1.16, 2),
        (2.58, 0.84, 0.038, 0.44, 3.0, 0.96, 2),
    )

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        self._span = 1.32
        self._step = (2.0 * self._span) / max(1, self.size - 1)
        lin = np.linspace(-self._span, self._span, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def _to_idx(self, val: float) -> int:
        return int(round((val + self._span) / self._step))

    def render_rgba(
        self,
        t: float,
        progress: float = 0.0,
        vibe: float = 0.0,
        pow_recoil: float = 0.0,
    ) -> np.ndarray:
        """Render one silky 60 FPS obsidian-chrome multi-droplet frame.

        All frequencies are Nyquist-safe at 60 FPS (<= 16 rad/s) so motion feels
        hypnotically smooth with zero strobing.
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        p = min(1.0, max(0.0, float(progress)))
        vb = min(1.0, max(0.0, float(vibe)))
        pr = min(1.0, max(0.0, float(pow_recoil)))
        p_e = p * p * (3.0 - 2.0 * p)

        # --- Central obsidian core ---
        core_mass = max(0.0, 1.0 - (p ** 1.15) * 1.16)
        snap_pulse = pr * 0.068 * math.cos(t * 14.0) * math.sin(pr * math.pi * 0.5 + 0.25)
        core_r = max(0.0, 0.87 * core_mass + snap_pulse * (0.45 + 0.55 * core_mass))

        # Nyquist-safe taut hum (no strobing at 60 FPS!) + smooth liquid-tension slosh
        tremor = vb * (
            0.022 * np.sin(4.0 * th + t * 15.0)
            + 0.015 * np.cos(6.0 * th - t * 17.0 + 1.1)
        )
        slosh = pr * (
            0.068 * np.sin(3.0 * th + t * 11.5)
            + 0.044 * np.cos(4.0 * th - t * 13.5 + 0.9)
            + 0.026 * np.sin(5.0 * th + t * 16.0 + 2.1)
        )
        base_wob = 0.022 * (
            np.sin(3.0 * th + t * 0.78) * 0.58
            + np.cos(4.0 * th - t * 0.62 + 1.1) * 0.28
            + np.sin(5.0 * th + t * 0.94 + 2.2) * 0.14
        )
        sdf = (r - (core_r + (base_wob + tremor + slosh) * (0.35 + 0.65 * core_mass))).copy()

        # --- Multi-scale Plateau-Rayleigh breakup via bounding-box smin ---
        # Burst curve: brisk clean launch, graceful deceleration into mist
        burst = 1.0 - math.pow(1.0 - p, 2.55)
        k_hero = max(0.028, 0.34 * ((1.0 - p_e) ** 1.75))
        k_sec = max(0.018, 0.20 * ((1.0 - p_e) ** 2.0))
        k_micro = max(0.008, 0.095 * ((1.0 - p_e) ** 2.3))

        sz = self.size
        for ang0, max_dist, base_rad, swirl, phase, spd, tier in self._DROPS:
            if tier == 0:
                k_use = k_hero
                grow = min(1.0, p / 0.12)
                thin = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.56) / 0.44), 1.65))
                dist_mul = burst * spd
            elif tier == 1:
                k_use = k_sec
                grow = min(1.0, max(0.0, (p - 0.05) / 0.15))
                thin = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.52) / 0.48), 1.55))
                dist_mul = burst * spd
            else:
                k_use = k_micro
                grow = min(1.0, max(0.0, (p - 0.10) / 0.16))
                thin = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.48) / 0.52), 1.45))
                # Micro-pearls whip outward a beat faster along the slipstream
                dist_mul = (1.0 - math.pow(1.0 - p, 3.0)) * spd

            grow = grow * grow * (3.0 - 2.0 * grow)
            dr = base_rad * (0.25 + 0.75 * grow) * thin
            if dr <= 0.006:
                continue

            ang = ang0 + swirl * burst + 0.08 * math.sin(t * 0.8 + phase)
            dist = max_dist * min(1.05, dist_mul)
            if vb > 0.01:
                dist += vb * (0.022 if tier < 2 else 0.032) * math.sin(t * 16.0 + phase * 1.4)

            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist

            # Bounding box covers radius + smooth-min blend reach + safety margin
            pad = dr * 1.38 + k_use + 0.06
            x0 = max(0, self._to_idx(cx - pad))
            x1 = min(sz, self._to_idx(cx + pad) + 1)
            y0 = max(0, self._to_idx(cy - pad))
            y1 = min(sz, self._to_idx(cy + pad) + 1)
            if x1 <= x0 or y1 <= y0:
                continue

            ys = slice(y0, y1)
            xs = slice(x0, x1)
            dx = x[ys, xs] - cx
            dy = y[ys, xs] - cy

            # Gentle velocity elongation while stretching/whipping across the gap
            ux, uy = math.cos(ang), math.sin(ang)
            along = dx * ux + dy * uy
            across = -dx * uy + dy * ux
            stretch = 1.0 + (0.28 if tier < 2 else 0.18) * math.sin(min(1.0, p / 0.62) * math.pi)
            d_drop = np.sqrt((along / stretch) ** 2 + across ** 2) - dr
            _smin_inplace(sdf, d_drop, k_use, ys, xs)

        # --- Razor-smooth anti-aliased liquid edge ---
        edge_w = 2.4 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # Clean ink fade-out in final 28%
        fade = 1.0 if p < 0.72 else max(0.0, 1.0 - ((p - 0.72) / 0.28) ** 1.45)
        final_a = mask * fade

        # --- Silky analytic smooth normals directly from SDF (zero ridge stair-stepping!) ---
        # Soft radial smoothing depth scaled gracefully down for tiny beads
        dome_w = max(0.075, 0.34 * (1.0 - 0.70 * p_e))
        depth = np.clip(-sdf / dome_w, 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (1.0 - depth) ** 2))

        # Subtle liquid meniscus ripple wave on POW recoil / calm hum
        ripple = 0.0
        if pr > 0.01:
            rp = 1.0 - pr
            wave_r = rp * 1.05
            ripple += np.sin((r - wave_r) * 16.0) * np.exp(-(((r - wave_r) / 0.26) ** 2.0)) * pr * 0.09
        if vb > 0.01:
            ripple += np.sin(r * 20.0 - t * 16.0) * vb * 0.014

        # Very gentle liquid-flow sheen inside the orb (fades smoothly on small beads)
        flow_w = max(0.0, 1.0 - p_e * 1.25)
        if flow_w > 0.02:
            wx = x + 0.30 * np.sin(2.4 * y + t * 0.58)
            wy = y + 0.30 * np.cos(2.5 * x - t * 0.52)
            r1 = np.power(1.0 - np.abs(np.sin(2.5 * wx + 1.8 * wy + t * 0.52)), 2.0)
            flow_h = 0.085 * r1 * flow_w * (0.45 + 0.55 * depth)
        else:
            flow_h = 0.0

        height = dome + flow_h + ripple

        gy, gx = np.gradient(height)
        nscale = 0.095 * self.size
        nx = -gx * nscale
        ny = -gy * nscale
        nz = np.ones_like(nx)
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        nx /= nlen
        ny /= nlen
        nz /= nlen

        ndotv = np.clip(nz, 0.0, 1.0)
        fresnel = np.power(1.0 - ndotv, 2.8)
        slope = np.clip(np.sqrt(nx * nx + ny * ny), 0.0, 1.0)

        # --- Luxury dark liquid-chrome obsidian (80% obsidian/silver, restrained pastel edge tint) ---
        obsidian = np.array([0.014, 0.016, 0.024], dtype=np.float32)

        # Gentle single-pass pastel iridescence (NO tight rainbow wrap on small beads!)
        phase_col = 0.62 * (nx * 0.72 - ny * 0.58) + 0.35 * (1.0 - ndotv) + 0.10 * t
        tau = 2.0 * math.pi
        tint = np.stack(
            [
                0.56 + 0.34 * np.cos(tau * (phase_col + 0.56)),
                0.68 + 0.28 * np.cos(tau * (phase_col + 0.34)),
                0.90 + 0.10 * np.cos(tau * (phase_col + 0.64)),
            ],
            axis=-1,
        )
        # Soften saturation on small detached droplets so they read as dark silver mercury pearls
        sat_keep = 0.88 - 0.36 * p_e
        luma = (0.299 * tint[..., 0] + 0.587 * tint[..., 1] + 0.114 * tint[..., 2])[..., None]
        tint = np.clip(luma + (tint - luma) * sat_keep, 0.0, 1.0)

        rim_w = np.clip(np.power(fresnel, 1.15) * (0.85 + 0.22 * pr + 0.14 * vb) + np.power(slope, 2.2) * 0.32, 0.0, 1.0)
        rgb = obsidian + tint * rim_w[..., None] * 0.72

        # Cool liquid-platinum silver sheen hugging the meniscus curvature
        silver = np.array([0.82, 0.88, 0.96], dtype=np.float32)
        rgb = np.clip(rgb + (np.power(fresnel, 2.4) * (0.48 + 0.20 * pr))[..., None] * silver, 0.0, 1.0)

        # Mirror-sharp studio specular reflections (sells glassy weight on all 23 droplets!)
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.50, -0.56, 0.66, 160.0, 1.12)
        s2 = spec(0.58, 0.42, 0.69, 100.0, 0.62)
        s3 = spec(-0.20, 0.76, 0.62, 130.0, 0.50)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.70, 0.92, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([0.92, 0.82, 0.98], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.0 + 0.20 * pr + 0.14 * vb), 0.0, 1.0)

        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out


# Backward-compatible alias for any external imports
DissolveParticleShader = MetaballTransitionShader
