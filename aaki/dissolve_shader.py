"""Procedural liquid-chrome oil-slick metaball shader for AAKI's appear & disappear states.

Completely separate from aaki/orb_shader.py (which stays untouched).
Uses polynomial smooth-minimum (smin) SDF blending with dramatic anticipation,
high-velocity droplet burst/whip-in, stretchy liquid necks, elastic impact recoil,
and an expanding iridescent shockwave ring. Zero dots, zero harsh seams.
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

    # 7 asymmetric droplets: 5 bold primaries + 2 fast outer micro-splashes
    # (angle, max_dist, base_radius, drift_swirl, phase, speed_mult)
    _DROPS = (
        (0.32, 1.12, 0.31, 0.68, 0.0, 1.08),
        (1.52, 1.18, 0.27, -0.58, 1.2, 1.00),
        (2.74, 1.06, 0.29, 0.52, 2.5, 0.94),
        (3.96, 1.20, 0.24, -0.74, 3.8, 1.12),
        (5.18, 1.14, 0.26, 0.60, 5.0, 1.04),
        (0.95, 1.24, 0.14, 0.95, 0.7, 1.28),
        (4.56, 1.24, 0.13, -0.92, 4.4, 1.26),
    )

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def render_rgba(self, t: float, progress: float = 0.0, impact: float = 0.0) -> np.ndarray:
        """Render one dramatic RGBA uint8 frame of the liquid-chrome metaball transition.

        `progress`:
          0.0  -> unified glossy orb (matches orb_shader.py silhouette & material)
          0.12 -> pressurized inward coil / anticipation wobble
          0.32 -> violent burst with long stretchy liquid-chrome tendrils
          0.55 -> crisp neck snap-off + expanding iridescent shockwave ring
          1.0  -> droplets flung wide, thinned & evaporated cleanly
        `impact`:
          0.0..1.0 -> optional burst flash + shockwave intensity (e.g. on appear snap-in).
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        p = min(1.0, max(0.0, float(progress)))
        imp = min(1.0, max(0.0, float(impact)))
        p_e = p * p * (3.0 - 2.0 * p)

        # --- Central mercury core: coil inward hard, then burst & collapse ---
        if p < 0.15:
            # Tense pressurized compression before ripping apart
            coil = math.sin((p / 0.15) * math.pi)
            core_r = 0.86 - 0.13 * coil
            wob_gain = 0.030 + 0.055 * coil
        else:
            q = (p - 0.15) / 0.85
            # Snap recoil swell right at release, then rapid drain into flying droplets
            release_pop = 0.095 * math.exp(-q * 11.0) * math.cos(q * 26.0)
            core_shrink = max(0.0, 1.0 - (q ** 0.92) * 1.18)
            core_r = max(0.0, 0.86 * core_shrink + release_pop)
            wob_gain = 0.032 + 0.068 * math.exp(-q * 3.8)

        core_wobble = wob_gain * (
            np.sin(3.0 * th + t * 1.8) * 0.52
            + np.cos(4.0 * th - t * 1.5 + 0.9) * 0.30
            + np.sin(5.0 * th + t * 3.1) * 0.18
        )
        sdf = r - (core_r + core_wobble * (0.45 + 0.55 * min(1.0, core_r / 0.86)))

        # --- Smooth-min blend radius k (long stretchy necks -> snappy pinch-off!) ---
        if p < 0.14:
            k_blend = 0.38
        elif p < 0.44:
            # Keep necks gooey & stretched through the explosive launch
            u_k = (p - 0.14) / 0.30
            k_blend = 0.38 - 0.18 * (u_k ** 1.4)
        else:
            # Rapid crisp surface-tension snap once past peak stretch
            u_k = (p - 0.44) / 0.56
            k_blend = max(0.022, 0.20 * ((1.0 - u_k) ** 2.6))

        # --- 7 asymmetric droplets shooting outward with snappy explosive curve ---
        split_t = min(1.0, max(0.0, (p - 0.10) / 0.90))
        # Fast explosive launch (ease-out quintic feel) -> wide coast
        launch = 1.0 - math.pow(1.0 - split_t, 3.0)
        env_grow = min(1.0, split_t / 0.14)
        env_grow = env_grow * env_grow * (3.0 - 2.0 * env_grow)
        env_fade = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.52) / 0.48), 1.55))

        for ang0, max_dist, base_rad, swirl, phase, spd in self._DROPS:
            ang = ang0 + swirl * launch + 0.16 * math.sin(t * 1.4 + phase)
            dist = max_dist * min(1.06, launch * spd) * (0.94 + 0.08 * math.sin(phase + p * 3.8))
            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist

            dr = base_rad * (0.28 + 0.72 * env_grow) * env_fade
            if dr <= 0.006:
                continue
            dx = x - cx
            dy = y - cy
            d_drop = np.sqrt(dx * dx + dy * dy) - dr
            # Slight elongation along travel axis while ripping away (velocity stretch!)
            if 0.04 < split_t < 0.60:
                stretch_k = math.sin(((split_t - 0.04) / 0.56) * math.pi) * 0.22
                ux, uy = math.cos(ang), math.sin(ang)
                proj = dx * ux + dy * uy
                d_drop += stretch_k * (proj * proj) / max(dr, 0.05) * 0.35
            d_drop += 0.015 * dr * np.sin(3.0 * np.arctan2(dy, dx) + t * 2.8 + phase)
            sdf = _smin(sdf, d_drop, k_blend)

        # --- Razor-sharp anti-aliased liquid edge ---
        edge_w = 2.6 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # Graceful evaporation fade in the last 22%
        global_fade = 1.0 if p < 0.78 else max(0.0, 1.0 - ((p - 0.78) / 0.22) ** 1.35)
        body_a = mask * global_fade

        # --- Real 3D droplet curvature + flowing liquid ridges from combined SDF ---
        dome_scale = max(0.11, 0.46 * (1.0 - 0.66 * p_e))
        depth = np.clip(-sdf / dome_scale, 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (1.0 - depth) ** 2))

        wx = x + 0.30 * np.sin(2.5 * y + t * 0.90) + 0.14 * np.cos(4.0 * x - t * 0.72)
        wy = y + 0.30 * np.cos(2.6 * x - t * 0.82) + 0.14 * np.sin(3.8 * y + t * 0.76)
        ridge1 = np.power(1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.82)), 1.9)
        ridge2 = np.power(1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.98 + 0.8 * ridge1)), 2.2)

        height = dome + (0.130 * ridge1 + 0.085 * ridge2) * (0.65 + 0.45 * (1.0 - depth))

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

        # --- Signature AAKI obsidian + oil-slick iridescence (softened on small beads) ---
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

        color_strength = np.clip(np.power(ridge_mask, 1.28) * (0.94 + 0.35 * p_e + 0.35 * imp) + 0.03, 0.0, 1.0)[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome sheen along stretched necks & steep crests
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 6.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.7) * (0.52 + 0.38 * imp)
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.84, 0.90, 0.98], dtype=np.float32), 0.0, 1.0)

        # Mirror-sharp studio specular reflections on every droplet
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 210.0, 1.20)
        s2 = spec(0.60, 0.42, 0.68, 120.0, 0.78)
        s3 = spec(-0.22, 0.76, 0.61, 140.0, 0.74)
        s4 = spec(0.28, -0.68, 0.68, 180.0, 0.70)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.96, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([1.0, 0.78, 0.95], dtype=np.float32)
            + s4[..., None] * np.array([0.92, 0.96, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.10 + 0.25 * p_e + 0.55 * imp), 0.0, 1.0)

        # Crisp prismatic Fresnel meniscus hugging the liquid contour (flares during coil/snap!)
        coil_flare = (math.sin((p / 0.16) * math.pi) * 0.55) if p < 0.16 else 0.0
        rim_line = np.exp(-(((sdf + 0.010) / 0.022) ** 2.0)) * (0.48 + 0.40 * p_e + coil_flare + 0.65 * imp)
        rgb = np.clip(rgb + rim_line[..., None] * irid * 0.78, 0.0, 1.0)

        # Bright pearly-cyan impact flash inside the orb right on snap-in / release!
        if imp > 0.01:
            flash = imp * (0.38 + 0.48 * fresnel_rim)
            rgb = np.clip(rgb + flash[..., None] * np.array([0.78, 0.94, 1.0], dtype=np.float32), 0.0, 1.0)

        # --- Dramatic expanding prismatic shockwave ring on split snap (p ≈ 0.30..0.78) ---
        ring_a = np.zeros_like(r)
        ring_rgb = np.array([0.48, 0.88, 1.0], dtype=np.float32)
        if 0.28 < p < 0.82:
            rp = (p - 0.28) / 0.54
            rr = 0.28 + rp * 0.98
            rw = 0.028 + rp * 0.032
            ring_env = math.sin(rp * math.pi) * (1.0 - rp * 0.45)
            ring_a = np.exp(-(((r - rr) / rw) ** 2.0)) * ring_env * 0.52
            # Subtle cyan/violet chromatic split inside shockwave
            ring_r = np.exp(-(((r - (rr + 0.016)) / rw) ** 2.0)) * ring_env * 0.38
            ring_b = np.exp(-(((r - (rr - 0.016)) / rw) ** 2.0)) * ring_env * 0.58
            ring_rgb_map = np.stack([ring_r * 0.92, ring_a * 0.88, ring_b * 1.15], axis=-1)
        elif imp > 0.02:
            rp = 1.0 - imp
            rr = 0.72 + rp * 0.54
            rw = 0.032 + rp * 0.028
            ring_a = np.exp(-(((r - rr) / rw) ** 2.0)) * imp * 0.62
            ring_r = np.exp(-(((r - (rr + 0.016)) / rw) ** 2.0)) * imp * 0.44
            ring_b = np.exp(-(((r - (rr - 0.016)) / rw) ** 2.0)) * imp * 0.72
            ring_rgb_map = np.stack([ring_r * 0.95, ring_a * 0.92, ring_b * 1.18], axis=-1)
        else:
            ring_rgb_map = ring_rgb

        final_a = body_a + ring_a * (1.0 - body_a)
        final_rgb = np.where(
            final_a[..., None] > 1e-4,
            (rgb * body_a[..., None] + ring_rgb_map * (1.0 - body_a[..., None]))
            / np.maximum(final_a[..., None], 1e-4),
            0.0,
        )

        out = self._out
        out[..., 0] = (np.clip(final_rgb[..., 0], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 1] = (np.clip(final_rgb[..., 1], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 2] = (np.clip(final_rgb[..., 2], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out


# Backward-compatible alias for any external imports
DissolveParticleShader = MetaballTransitionShader
