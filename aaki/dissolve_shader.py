"""Procedural liquid-chrome oil-slick metaball shader for AAKI's appear & disappear states.

Completely separate from aaki/orb_shader.py (which stays untouched).
Uses polynomial smooth-minimum (smin) SDF blending so glossy dark obsidian
mercury droplets stretch liquid necks, pinch cleanly apart, drift outward,
and evaporate on disappear — and reverse-fuse seamlessly back into a single
living orb on appear. Zero dots, zero harsh seams.
"""

from __future__ import annotations

import math

import numpy as np


def _smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    """Polynomial smooth minimum for organic liquid-mercury surface tension."""
    h = np.clip(0.5 + 0.5 * (b - a) / max(k, 1e-4), 0.0, 1.0)
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


class MetaballTransitionShader:
    """Vectorized real-time HiDPI liquid-chrome metaball split & merge renderer."""

    # Five asymmetric satellite droplets (angle, max_dist, base_radius, drift_swirl, phase)
    _DROPS = (
        (0.38, 0.88, 0.30, 0.52, 0.0),
        (1.64, 0.96, 0.26, -0.44, 1.2),
        (2.86, 0.84, 0.28, 0.38, 2.5),
        (4.12, 0.98, 0.22, -0.58, 3.8),
        (5.28, 0.90, 0.25, 0.46, 5.0),
    )

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def render_rgba(self, t: float, progress: float = 0.0) -> np.ndarray:
        """Render one crisp RGBA uint8 frame of the liquid-chrome metaball transition.

        `progress`:
          0.0 -> unified glossy orb (matches orb_shader.py silhouette & material)
          0.35 -> stretchy liquid necks pinching off into satellite mercury beads
          0.75 -> discrete glossy droplets drifting smoothly outward
          1.0 -> droplets thinned & evaporated cleanly into transparent air
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        p = min(1.0, max(0.0, float(progress)))
        p_e = p * p * (3.0 - 2.0 * p)

        # --- Central mercury core ---
        # Subtle anticipation swell at p ≈ 0.12 before shedding mass into droplets
        swell = 0.036 * math.sin(min(1.0, p / 0.28) * math.pi) if p < 0.28 else 0.0
        core_shrink = max(0.0, 1.0 - (p ** 1.25) * 1.12)
        core_wobble = (
            (0.024 + 0.032 * math.sin(min(1.0, p * 2.0) * math.pi))
            * (np.sin(3.0 * th + t * 1.15) * 0.65 + np.cos(4.0 * th - t * 0.92 + 0.9) * 0.35)
        )
        core_r = max(0.0, 0.86 * core_shrink + swell)
        sdf = r - (core_r + core_wobble * (0.45 + 0.55 * core_shrink))

        # --- Smooth-min blend radius k (thick liquid necks early, crisp pinch-off mid-way) ---
        if p < 0.32:
            k_blend = 0.34 - 0.08 * (p / 0.32)
        else:
            k_blend = max(0.038, 0.26 * ((1.0 - (p - 0.32) / 0.68) ** 1.65))

        # --- Blend 5 asymmetric glossy satellite mercury droplets via smin ---
        split_t = min(1.0, max(0.0, (p - 0.02) / 0.96))
        # Outward glide accelerates gently out of the core, then coasts smoothly
        out_curve = math.pow(split_t, 0.72)
        # Droplet size: emerges smoothly, peaks around p=0.38, then thins & vanishes at p=1.0
        env_grow = min(1.0, split_t / 0.24)
        env_grow = env_grow * env_grow * (3.0 - 2.0 * env_grow)
        env_fade = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.42) / 0.58), 1.45))

        for ang0, max_dist, base_rad, swirl, phase in self._DROPS:
            ang = ang0 + swirl * split_t + 0.14 * math.sin(t * 1.2 + phase)
            dist = max_dist * out_curve * (0.94 + 0.08 * math.sin(phase + p * 3.1))
            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist

            dr = base_rad * (0.35 + 0.65 * env_grow) * env_fade
            if dr <= 0.008:
                continue
            dx = x - cx
            dy = y - cy
            d_drop = np.sqrt(dx * dx + dy * dy) - dr
            # Slight organic wobble on each detached droplet
            d_drop += 0.012 * dr * np.sin(3.0 * np.arctan2(dy, dx) + t * 2.4 + phase)
            sdf = _smin(sdf, d_drop, k_blend)

        # --- Razor-sharp anti-aliased liquid edge ---
        edge_w = 2.6 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # Global graceful evaporation fade in the last 24% so droplets vanish softly
        global_fade = 1.0 if p < 0.74 else max(0.0, 1.0 - ((p - 0.74) / 0.26) ** 1.35)
        final_a = mask * global_fade

        # --- Real 3D droplet curvature + flowing liquid ridges from combined SDF ---
        # Scale dome thickness dynamically so even small pinched beads stay round & glossy!
        dome_scale = max(0.11, 0.46 * (1.0 - 0.68 * p_e))
        depth = np.clip(-sdf / dome_scale, 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (1.0 - depth) ** 2))

        wx = x + 0.30 * np.sin(2.5 * y + t * 0.78) + 0.14 * np.cos(4.0 * x - t * 0.62)
        wy = y + 0.30 * np.cos(2.6 * x - t * 0.72) + 0.14 * np.sin(3.8 * y + t * 0.68)
        ridge1 = np.power(1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.68)), 1.9)
        ridge2 = np.power(1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.85 + 0.8 * ridge1)), 2.2)

        height = dome + (0.125 * ridge1 + 0.080 * ridge2) * (0.65 + 0.45 * (1.0 - depth))

        gy, gx = np.gradient(height)
        nscale = 0.115 * self.size
        nx = -gx * nscale
        ny = -gy * nscale
        nz = np.ones_like(nx)
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        nx /= nlen
        ny /= nlen
        nz /= nlen

        ndotv = np.clip(nz, 0.0, 1.0)
        fresnel_rim = np.power(1.0 - ndotv, 3.0)
        slope = np.clip(np.sqrt(nx * nx + ny * ny), 0.0, 1.0)
        ridge_mask = np.clip(np.power(slope, 1.38) * 1.18 + fresnel_rim * 0.92, 0.0, 1.0)

        # --- Signature AAKI obsidian + oil-slick iridescence (mirrors orb_shader.py) ---
        obsidian = np.array([0.015, 0.017, 0.025], dtype=np.float32)
        film = (
            1.18 * (1.0 - ndotv) * (1.0 - 0.32 * p_e)
            + 0.72 * (ridge1 * 0.65 + ridge2 * 0.55) * (1.0 - 0.30 * p_e)
            + 0.38 * (nx * 0.78 - ny * 0.62)
            + 0.16 * t
            + 0.28 * p_e
        )
        tau = 2.0 * math.pi
        f_freq = 1.12 * (1.0 - 0.26 * p_e)
        irid = np.stack(
            [
                0.50 + 0.50 * np.cos(tau * (film * f_freq + 0.02)),
                0.48 + 0.50 * np.cos(tau * (film * f_freq + 0.36)),
                0.54 + 0.46 * np.cos(tau * (film * f_freq + 0.64)),
            ],
            axis=-1,
        )
        luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        irid = np.clip(luma + (irid - luma) * 1.95, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.12), 0.0, 1.0)

        color_strength = np.clip(np.power(ridge_mask, 1.28) * (0.94 + 0.28 * p_e) + 0.03, 0.0, 1.0)[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome sheen along droplet necks & steep crests
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 6.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.7) * 0.52
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.84, 0.90, 0.98], dtype=np.float32), 0.0, 1.0)

        # Mirror-sharp studio specular reflections on every droplet!
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 210.0, 1.18)
        s2 = spec(0.60, 0.42, 0.68, 120.0, 0.76)
        s3 = spec(-0.22, 0.76, 0.61, 140.0, 0.72)
        s4 = spec(0.28, -0.68, 0.68, 180.0, 0.68)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.96, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([1.0, 0.78, 0.95], dtype=np.float32)
            + s4[..., None] * np.array([0.92, 0.96, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.08 + 0.20 * p_e), 0.0, 1.0)

        # Crisp thin prismatic Fresnel meniscus hugging the liquid contour
        rim_line = np.exp(-(((sdf + 0.010) / 0.022) ** 2.0)) * (0.45 + 0.35 * p_e)
        rgb = np.clip(rgb + rim_line[..., None] * irid * 0.65, 0.0, 1.0)

        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out


# Backward-compatible alias for any external imports
DissolveParticleShader = MetaballTransitionShader
