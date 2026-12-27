"""Procedural sentient liquid-chrome ferrofluid transition with tactile SNAP physics.

Completely separate from aaki/orb_shader.py (which stays untouched).
No cheap painted rings, no milky flashes, no rubber window scaling.
All vibration, rupture, magnetic whip-in, and post-merge liquid-tension recoil
happen inside the real obsidian ferrofluid SDF and 3D heightfield normals.
"""

from __future__ import annotations

import math

import numpy as np


def _smin(a: np.ndarray, b: np.ndarray, k: float) -> np.ndarray:
    """Polynomial smooth minimum for heavy, glossy ferrofluid surface tension."""
    h = np.clip(0.5 + 0.5 * (b - a) / max(k, 1e-4), 0.0, 1.0)
    return b * (1.0 - h) + a * h - k * h * (1.0 - h)


class MetaballTransitionShader:
    """Vectorized HiDPI renderer for fast, tactile obsidian ferrofluid split & merge."""

    # 4 heavy asymmetric primary lobes + 1 fast secondary satellite
    # (angle, max_dist, base_radius, drift_swirl, phase, speed_mult)
    _DROPS = (
        (0.42, 0.98, 0.36, 0.50, 0.0, 1.04),
        (2.08, 1.04, 0.32, -0.44, 1.7, 0.98),
        (3.52, 0.92, 0.34, 0.40, 3.1, 1.02),
        (5.04, 1.06, 0.28, -0.54, 4.6, 1.08),
        (1.26, 1.14, 0.17, 0.72, 2.3, 1.18),
    )

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def render_rgba(
        self,
        t: float,
        progress: float = 0.0,
        vibe: float = 0.0,
        pow_recoil: float = 0.0,
    ) -> np.ndarray:
        """Render one fast, tactile sentient ferrofluid frame.

        `progress`:
          0.0 -> unified heavy obsidian orb (matches orb_shader.py)
          0.35 -> sharp magnetic rupture / whip-in with stretchy smin filaments
          1.0 -> lobes glided out & thinned cleanly into ink-nothingness
        `vibe`:
          0.0..1.0 -> tight pre-snap surface-tension vibration/tremor intensity.
        `pow_recoil`:
          0.0..1.0 -> decaying post-snap liquid-tension wobble & deep surface ripple
                      right after lobes slam together (or right as orb ruptures).
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        p = min(1.0, max(0.0, float(progress)))
        vb = min(1.0, max(0.0, float(vibe)))
        pr = min(1.0, max(0.0, float(pow_recoil)))
        p_e = p * p * (3.0 - 2.0 * p)

        # --- Heavy zero-G core with real liquid-tension vibration & POW slosh ---
        core_mass = max(0.0, 1.0 - (p ** 1.18) * 1.12)
        # Sharp radial compression/expansion wave directly in SDF (no cartoon window bounce!)
        snap_pulse = pr * 0.095 * math.cos(t * 28.0) * math.sin(pr * math.pi * 0.5 + 0.35)
        core_r = max(0.0, 0.87 * core_mass + snap_pulse * (0.45 + 0.55 * core_mass))

        # High-frequency taut vibration before the SNAP + bold alien multi-harmonic slosh on POW!
        tremor = vb * (
            0.032 * np.sin(5.0 * th + t * 34.0)
            + 0.024 * np.cos(7.0 * th - t * 41.0 + 1.2)
            + 0.016 * np.sin(9.0 * th + t * 48.0)
        )
        slosh = pr * (
            0.082 * np.sin(3.0 * th + t * 14.0)
            + 0.056 * np.cos(4.0 * th - t * 18.0 + 0.8)
            + 0.038 * np.sin(5.0 * th + t * 23.0 + 2.0)
        )
        base_wob = 0.024 * (
            np.sin(3.0 * th + t * 0.85) * 0.58
            + np.cos(4.0 * th - t * 0.68 + 1.1) * 0.28
            + np.sin(5.0 * th + t * 1.05 + 2.2) * 0.14
        )
        sdf = r - (core_r + (base_wob + tremor + slosh) * (0.35 + 0.65 * core_mass))

        # --- Stretchy ferrofluid bridges snapping sharply apart ---
        if p < 0.26:
            k_blend = 0.44 - 0.12 * (p / 0.26)
        else:
            # Crisp fast surface-tension sever once lobes whip past critical distance
            u_k = (p - 0.26) / 0.74
            k_blend = max(0.020, 0.32 * ((1.0 - u_k) ** 2.4))

        # Fast ease-out burst curve so the rupture/merge feels snappy & physical
        burst = 1.0 - math.pow(1.0 - p, 2.75)

        for ang0, max_dist, base_rad, swirl, phase, spd in self._DROPS:
            ang = ang0 + swirl * burst + 0.10 * math.sin(t * 0.8 + phase)
            dist = max_dist * min(1.04, burst * spd)
            # Tight magnetic jitter on each lobe during pre-snap vibration!
            if vb > 0.01:
                dist += vb * 0.042 * math.sin(t * 38.0 + phase * 1.7)
                ang += vb * 0.045 * math.cos(t * 33.0 + phase * 2.1)

            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist

            grow = min(1.0, p / 0.14)
            grow = grow * grow * (3.0 - 2.0 * grow)
            thin = max(0.0, 1.0 - math.pow(max(0.0, (p - 0.56) / 0.44), 1.6))
            dr = base_rad * (0.28 + 0.72 * grow) * thin
            if dr <= 0.008:
                continue

            dx = x - cx
            dy = y - cy
            # Pronounced magnetic elongation while stretching/whipping across the gap
            ux, uy = math.cos(ang), math.sin(ang)
            along = dx * ux + dy * uy
            across = -dx * uy + dy * ux
            stretch = 1.0 + 0.36 * math.sin(min(1.0, p / 0.65) * math.pi)
            d_drop = np.sqrt((along / stretch) ** 2 + across ** 2) - dr
            # Lobe itself shudders from vibration / surface-tension recoil after sever
            lobe_j = (vb * 0.065 + pr * 0.055) * dr * np.sin(4.0 * np.arctan2(dy, dx) + t * 28.0 + phase)
            sdf = _smin(sdf, d_drop + lobe_j, k_blend)

        # --- Razor-sharp anti-aliased edge ---
        edge_w = 2.6 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # Clean ink fade-out in final 26%
        fade = 1.0 if p < 0.74 else max(0.0, 1.0 - ((p - 0.74) / 0.26) ** 1.4)
        final_a = mask * fade

        # --- Deep liquid 3D dome + vigorous surface-tension ripple wave ---
        dome_scale = max(0.13, 0.48 * (1.0 - 0.56 * p_e))
        depth = np.clip(-sdf / dome_scale, 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (1.0 - depth) ** 2))

        wx = x + 0.34 * np.sin(2.5 * y + t * 0.72) + 0.16 * np.cos(4.1 * x - t * 0.56)
        wy = y + 0.34 * np.cos(2.6 * x - t * 0.66) + 0.16 * np.sin(3.9 * y + t * 0.60)
        r1 = np.power(1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.62)), 1.9)
        r2 = np.power(1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.78 + 0.8 * r1)), 2.2)

        # Tactile liquid ripple waves rolling straight across the obsidian glass!
        ripple = 0.0
        if pr > 0.01:
            rp = 1.0 - pr
            wave_r = rp * 1.10
            ripple += (
                np.sin((r - wave_r) * 24.0)
                * np.exp(-(((r - wave_r) / 0.24) ** 2.0))
                * pr
                * 0.14
            )
        if vb > 0.01:
            ripple += np.sin(r * 34.0 - t * 42.0) * vb * 0.028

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
        ridge_mask = np.clip(np.power(slope, 1.44) * 1.18 + fresnel_rim * 0.90, 0.0, 1.0)

        # --- Deep velvet obsidian + crisp oil-slick liquid-chrome sheen ---
        obsidian = np.array([0.012, 0.014, 0.022], dtype=np.float32)
        film = (
            1.28 * (1.0 - ndotv) * (1.0 - 0.32 * p_e)
            + 0.78 * (r1 * 0.65 + r2 * 0.55) * (1.0 - 0.26 * p_e)
            + 0.42 * (nx * 0.78 - ny * 0.62)
            + 0.14 * t
            + 0.28 * pr
            + 0.18 * vb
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
        irid = np.clip(luma + (irid - luma) * 1.82, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.16), 0.0, 1.0)

        # Deep obsidian interiors — energy gleams strictly through ridges & curved rims
        color_strength = np.clip(
            np.power(ridge_mask, 1.36) * (0.88 + 0.28 * pr + 0.18 * vb) + 0.02,
            0.0,
            1.0,
        )[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome flash gliding along tense vibrating ridges (NO flat white wash!)
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 7.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.8) * (0.48 + 0.32 * pr + 0.24 * vb)
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.84, 0.90, 0.99], dtype=np.float32), 0.0, 1.0)

        # Razor-sharp studio specular reflections
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 240.0, 1.15)
        s2 = spec(0.60, 0.42, 0.68, 150.0, 0.72)
        s3 = spec(-0.22, 0.76, 0.61, 170.0, 0.66)
        s4 = spec(0.28, -0.68, 0.68, 210.0, 0.64)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.94, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([0.96, 0.78, 0.96], dtype=np.float32)
            + s4[..., None] * np.array([0.90, 0.95, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.04 + 0.28 * pr + 0.22 * vb), 0.0, 1.0)

        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out


# Backward-compatible alias for any external imports
DissolveParticleShader = MetaballTransitionShader
