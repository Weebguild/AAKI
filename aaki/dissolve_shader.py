"""Procedural sentient liquid-chrome ferrofluid transition for AAKI's appear & disappear.

Completely separate from aaki/orb_shader.py (which stays untouched).
Zero cartoon flashes, zero painted shockwave rings, zero rubber bounce.
Renders heavy, ink-black obsidian mercury lobes linked by thick, silky-smooth
polynomial-smin filaments that slowly peel apart under zero-G magnetic tension
on disappear — and glide inward, magnetically bridge, and fold smoothly into a
single living orb on appear.
"""

from __future__ import annotations

import math

import numpy as np


def _smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    """Polynomial smooth minimum for heavy, glossy ferrofluid surface tension."""
    h = np.clip(0.5 + 0.5 * (b - a) / max(k, 1e-4), 0.0, 1.0)
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


class MetaballTransitionShader:
    """Vectorized HiDPI renderer for sentient obsidian ferrofluid split & merge."""

    # 4 heavy asymmetric primary lobes + 1 subtle drifting tendril satellite
    # (angle, max_dist, base_radius, drift_swirl, phase, delay)
    _DROPS = (
        (0.42, 0.96, 0.36, 0.48, 0.0, 0.00),
        (2.08, 1.02, 0.32, -0.42, 1.7, 0.06),
        (3.52, 0.90, 0.34, 0.38, 3.1, 0.03),
        (5.04, 1.04, 0.28, -0.52, 4.6, 0.09),
        (1.26, 1.12, 0.17, 0.68, 2.3, 0.14),
    )

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def render_rgba(self, t: float, progress: float = 0.0, impact: float = 0.0) -> np.ndarray:
        """Render one deep, glossy, sentient ferrofluid frame.

        `progress`:
          0.0 -> unified heavy obsidian orb (matched seamlessly to orb_shader.py)
          0.35 -> deep magnetic elongation with thick liquid-chrome bridges
          0.62 -> filaments silently severing into gliding mercury lobes
          1.0 -> dissolved smoothly into ink-nothingness
        `impact`:
          0.0..1.0 -> subtle internal liquid-ridge ripple energy (no flash, no bounce).
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        p = min(1.0, max(0.0, float(progress)))
        imp = min(1.0, max(0.0, float(impact)))
        p_e = p * p * (3.0 - 2.0 * p)

        # --- Heavy zero-G core: slow muscular warp, calm gradual mass transfer ---
        # Subtle breathing elongation (never frantic, never rubbery)
        core_mass = max(0.0, 1.0 - (p ** 1.35) * 1.08)
        core_r = 0.87 * core_mass
        # Smooth organic alien contour (matches orb_shader's 3-6 harmonic poise)
        wob_amp = 0.026 + 0.036 * math.sin(min(1.0, p * 1.35) * math.pi)
        core_wobble = wob_amp * (
            np.sin(3.0 * th + t * 0.78) * 0.56
            + np.cos(4.0 * th - t * 0.62 + 1.1) * 0.28
            + np.sin(5.0 * th + t * 0.94 + 2.2) * 0.16
        )
        sdf = r - (core_r + core_wobble * (0.4 + 0.6 * core_mass))

        # --- Thick, sculptural ferrofluid bridges (smooth magnetic pinch) ---
        # Starts very lush & continuous, tapers cleanly & decisively without snapping harshly
        k_blend = 0.44 * math.pow(1.0 - p_e, 1.38) + 0.028

        # Smooth, heavy cubic ease-in-out glide
        for ang0, max_dist, base_rad, swirl, phase, delay in self._DROPS:
            u_d = min(1.0, max(0.0, (p - delay) / max(0.25, 1.0 - delay)))
            # Smooth heavy momentum curve (slow peel -> fluid glide -> calm deceleration)
            glide = u_d * u_d * (3.0 - 2.0 * u_d)
            ang = ang0 + swirl * glide + 0.10 * math.sin(t * 0.65 + phase)
            dist = max_dist * (glide ** 0.88)

            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist

            # Lobes emerge organically with full weight, then gently thin at the very end
            grow = min(1.0, u_d / 0.22)
            grow = grow * grow * (3.0 - 2.0 * grow)
            thin = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.52) / 0.48), 1.65))
            dr = base_rad * (0.24 + 0.76 * grow) * thin
            if dr <= 0.008:
                continue

            dx = x - cx
            dy = y - cy
            # Subtle magnetic elongation along axis while bridging/separating
            ux, uy = math.cos(ang), math.sin(ang)
            along = dx * ux + dy * uy
            across = -dx * uy + dy * ux
            stretch = 1.0 + 0.26 * math.sin(min(1.0, u_d / 0.72) * math.pi)
            d_drop = np.sqrt((along / stretch) ** 2 + across ** 2) - dr
            d_drop += 0.012 * dr * np.sin(3.0 * np.arctan2(dy, dx) + t * 1.15 + phase)
            sdf = _smin(sdf, d_drop, k_blend)

        # --- Razor-sharp anti-aliased edge ---
        edge_w = 2.6 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # Graceful ink-dissolve alpha fade only in the final 28%
        fade = 1.0 if p < 0.72 else max(0.0, 1.0 - ((p - 0.72) / 0.28) ** 1.45)
        final_a = mask * fade

        # --- Deep liquid 3D dome + flowing magnetic surface wave from combined SDF ---
        dome_scale = max(0.14, 0.48 * (1.0 - 0.58 * p_e))
        depth = np.clip(-sdf / dome_scale, 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (1.0 - depth) ** 2))

        wx = x + 0.34 * np.sin(2.5 * y + t * 0.58) + 0.16 * np.cos(4.1 * x - t * 0.44)
        wy = y + 0.34 * np.cos(2.6 * x - t * 0.52) + 0.16 * np.sin(3.9 * y + t * 0.48)
        r1 = np.power(1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.50)), 1.9)
        r2 = np.power(1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.64 + 0.8 * r1)), 2.2)

        # Internal concentric liquid ripple when lobes fuse into the single orb (no window bounce!)
        ripple = 0.0
        if imp > 0.01:
            rp = 1.0 - imp
            ring_r = rp * 1.05
            ripple = np.sin((r - ring_r) * 18.0) * np.exp(-(((r - ring_r) / 0.22) ** 2.0)) * imp * 0.065

        height = dome + (0.140 * r1 + 0.090 * r2) * (0.55 + 0.55 * (1.0 - depth)) + ripple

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
        fresnel_rim = np.power(1.0 - ndotv, 3.2)
        slope = np.clip(np.sqrt(nx * nx + ny * ny), 0.0, 1.0)
        ridge_mask = np.clip(np.power(slope, 1.48) * 1.15 + fresnel_rim * 0.88, 0.0, 1.0)

        # --- Deep velvet obsidian + restrained, luxury oil-slick iridescence ---
        obsidian = np.array([0.012, 0.014, 0.022], dtype=np.float32)
        film = (
            1.28 * (1.0 - ndotv) * (1.0 - 0.34 * p_e)
            + 0.78 * (r1 * 0.65 + r2 * 0.55) * (1.0 - 0.28 * p_e)
            + 0.42 * (nx * 0.78 - ny * 0.62)
            + 0.12 * t
            + 0.16 * imp
        )
        tau = 2.0 * math.pi
        f_freq = 1.08 * (1.0 - 0.22 * p_e)
        irid = np.stack(
            [
                0.48 + 0.48 * np.cos(tau * (film * f_freq + 0.04)),
                0.46 + 0.48 * np.cos(tau * (film * f_freq + 0.38)),
                0.56 + 0.44 * np.cos(tau * (film * f_freq + 0.66)),
            ],
            axis=-1,
        )
        luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        irid = np.clip(luma + (irid - luma) * 1.78, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.18), 0.0, 1.0)

        # Keep interiors rich & dark obsidian — color lives strictly on ridges & curving rims
        color_strength = np.clip(np.power(ridge_mask, 1.38) * 0.86 + 0.02, 0.0, 1.0)[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome glint gliding along steep magnetic ridges
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 7.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.9) * (0.46 + 0.18 * imp)
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.82, 0.89, 0.98], dtype=np.float32), 0.0, 1.0)

        # Razor-sharp studio specular reflections (gives heavy glass/mercury weight)
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 240.0, 1.15)
        s2 = spec(0.60, 0.42, 0.68, 150.0, 0.72)
        s3 = spec(-0.22, 0.76, 0.61, 170.0, 0.64)
        s4 = spec(0.28, -0.68, 0.68, 210.0, 0.62)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.94, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([0.96, 0.78, 0.96], dtype=np.float32)
            + s4[..., None] * np.array([0.90, 0.95, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.02 + 0.16 * imp), 0.0, 1.0)

        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out


# Backward-compatible alias for any external imports
DissolveParticleShader = MetaballTransitionShader
