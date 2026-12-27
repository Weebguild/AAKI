"""Procedural liquid-glass iridescent orb shader (NumPy, real-time, zero extra deps).

v2: Smooth spherical-meniscus normals (eliminates edge pinching), soft studio
window reflections, subtle floating drop-shadow + atmospheric light bleed,
thin-film iridescence, and full audio reactivity.
"""

from __future__ import annotations

import math

import numpy as np


class LiquidOrbShader:
    """Vectorized real-time renderer producing RGBA uint8 frames."""

    def __init__(self, size: int = 152) -> None:
        self.size = int(size)
        # Slightly wider coordinate range to give room for soft float shadow & rim glow
        lin = np.linspace(-1.46, 1.46, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

    def _radius_field(self, th: np.ndarray, t: float, lvl_e: float) -> np.ndarray:
        breath = 0.014 * math.sin(t * 1.1) + 0.095 * lvl_e
        wobble_amp = (0.86 + 0.14 * math.sin(t * 0.42)) * (1.0 + 1.15 * lvl_e)
        wobble = (
            0.032 * np.sin(3.0 * th + t * 0.56)
            + 0.024 * np.cos(4.0 * th - t * 0.44 + 1.1)
            + 0.017 * np.sin(5.0 * th + t * 0.70 + 2.3)
            + 0.010 * np.cos(6.0 * th - t * 0.84 + 0.6)
            + 0.016 * lvl_e * np.sin(7.0 * th - t * 2.2)
        )
        return (0.86 + breath) + wobble * wobble_amp

    def render_rgba(self, t: float, level: float = 0.0) -> np.ndarray:
        """Render one RGBA uint8 frame (H, W, 4) for time `t` (seconds)."""
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        lvl = min(1.0, max(0.0, float(level)))
        lvl_e = lvl * lvl * (3.0 - 2.0 * lvl)

        radius = self._radius_field(th, t, lvl_e)
        sdf = r - radius  # negative inside orb

        # --- Smooth anti-aliased silhouette (soft optical glass feather) ---
        edge_w = 0.055
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # --- 3D smooth meniscus heightfield (clamped so rim normals never spike!) ---
        rn_raw = r / np.maximum(radius, 0.25)
        rn = np.clip(rn_raw, 0.0, 1.0)
        # Keep sphere derivative finite right up to the rim for buttery rounded glass
        dome = np.sqrt(np.maximum(0.0, 1.0 - (rn * 0.94) ** 2))

        # Traveling organic liquid facets
        rim_weight = np.clip(rn**1.6, 0.0, 1.0)
        wave_amp = 1.0 + 0.85 * lvl_e
        q1 = np.sin(3.2 * x + 2.0 * y + t * 0.72) * np.cos(2.6 * y - 1.8 * x - t * 0.52)
        q2 = np.sin(4.9 * x - 3.4 * y - t * 0.88 + q1 * 1.2)
        q3 = np.cos(3.8 * (x * x - y * y) + 2.8 * x * y + t * 0.62)
        q4 = np.sin(5.8 * r - 4.0 * th + t * 0.80)

        height = (
            dome
            + (0.072 * q1 + 0.042 * q2 + 0.036 * q3) * (0.22 + 0.82 * rim_weight) * wave_amp
            + (0.020 + 0.034 * lvl_e) * q4 * rim_weight
        )

        # Smooth analytical-style normals (scaled gently near extreme rim)
        gy, gx = np.gradient(height)
        rim_damp = 1.0 - 0.35 * np.clip((rn_raw - 0.88) / 0.14, 0.0, 1.0)
        scale = 14.5 * (self.size / 152.0) * rim_damp
        nx = -gx * scale
        ny = -gy * scale
        nz = np.ones_like(nx)
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        nx /= nlen
        ny /= nlen
        nz /= nlen

        # Soft Fresnel curves (smooth glass falloff, no harsh crust!)
        ndotv = np.clip(nz, 0.0, 1.0)
        fresnel = np.power(1.0 - ndotv, 1.55)
        fresnel_rim = np.power(1.0 - ndotv, 2.8)
        grad_mag = np.sqrt(gx * gx + gy * gy) * (self.size / 152.0)
        crease = np.clip((grad_mag - 0.028) * 11.0, 0.0, 1.0) * np.clip(1.0 - np.maximum(0.0, rn_raw - 0.96) * 10.0, 0.0, 1.0)

        # --- Pearlescent translucent core ---
        core_mix = np.clip(0.5 + 0.42 * np.sin(1.6 * x - 1.2 * y + t * 0.32 + q1 * 0.8), 0.0, 1.0)
        core_pink = np.array([0.84, 0.70, 0.97], dtype=np.float32)
        core_blue = np.array([0.55, 0.79, 0.99], dtype=np.float32)
        core_mint = np.array([0.56, 0.95, 0.89], dtype=np.float32)

        core = (1.0 - core_mix)[..., None] * core_blue + core_mix[..., None] * core_pink
        aqua_w = np.clip(0.5 + 0.5 * np.sin(2.2 * x + 1.7 * y - t * 0.40), 0.0, 1.0) * (rn**1.2) * 0.62
        core = (1.0 - aqua_w)[..., None] * core + aqua_w[..., None] * core_mint

        # --- Thin-film optical iridescence ---
        film_thickness = (
            1.08 * fresnel
            + 0.38 * (q1 + 0.5 * q2 + 0.35 * q3) * (0.30 + 0.85 * rim_weight)
            + 0.26 * (nx * 0.75 - ny * 0.6)
            + 0.12 * t
            + 0.32 * lvl_e
        )
        tau = 2.0 * math.pi
        irid_r = 0.52 + 0.48 * np.cos(tau * (film_thickness * 1.12 + 0.08))
        irid_g = 0.52 + 0.48 * np.cos(tau * (film_thickness * 1.12 + 0.39))
        irid_b = 0.54 + 0.46 * np.cos(tau * (film_thickness * 1.12 + 0.68))
        irid = np.stack([irid_r, irid_g, irid_b], axis=-1)

        luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        irid = np.clip(luma + (irid - luma) * 1.72, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.18), 0.0, 1.0)

        blend_w = np.clip(0.14 + 0.84 * fresnel + 0.26 * crease, 0.0, 0.94)[..., None]
        rgb = (1.0 - blend_w) * core + blend_w * irid

        # Deep sapphire-teal refraction pockets inside the glass
        pocket_col = np.array([0.02, 0.06, 0.16], dtype=np.float32)
        pocket_w = np.clip(
            fresnel_rim * (0.62 + 0.58 * crease)
            + 0.38 * np.clip(np.sin(5.0 * th - t * 0.50 + q2 * 2.1), 0.0, 1.0) * (rn**2.1) * (0.45 + 0.65 * crease),
            0.0,
            0.86,
        )[..., None]
        rgb = (1.0 - pocket_w) * rgb + pocket_w * pocket_col

        # Warm amber/coral caustic refraction flashes
        caustic_mask = np.clip(
            np.power(np.maximum(0.0, np.cos(tau * (film_thickness * 1.18 + 0.01))), 4.0)
            * (rn**1.7)
            * (0.42 + 0.72 * crease),
            0.0,
            0.88,
        )[..., None]
        rgb = np.clip(rgb + caustic_mask * np.array([1.0, 0.36, 0.08], dtype=np.float32) * 0.62, 0.0, 1.0)

        # --- Studio glass reflections (gives authentic floating-sphere depth) ---
        # 1. Soft curved upper-left studio softbox / window reflection
        win_ang = np.exp(-((nx + 0.42) ** 2 / 0.10 + (ny + 0.48) ** 2 / 0.045))
        win_arc = np.clip(win_ang * np.clip(nz, 0.0, 1.0), 0.0, 1.0)
        # 2. Razor-crisp wet catchlight glint
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s_key = spec(-0.48, -0.54, 0.69, 110.0, 0.88)
        s_bounce = spec(0.56, 0.48, 0.67, 42.0, 0.42)
        s_under = spec(-0.14, 0.74, 0.66, 60.0, 0.48)  # upward caustic bounce

        reflections = (
            win_arc[..., None] * np.array([0.96, 0.97, 1.0], dtype=np.float32) * 0.42
            + s_key[..., None] * np.array([1.0, 0.99, 1.0], dtype=np.float32)
            + s_bounce[..., None] * np.array([0.55, 0.96, 1.0], dtype=np.float32)
            + s_under[..., None] * np.array([1.0, 0.84, 0.96], dtype=np.float32)
        )
        rgb = np.clip(rgb + reflections * (1.0 + 0.25 * lvl_e), 0.0, 1.0)

        # Gentle subsurface bottom lift (helps orb read as buoyant & floating)
        subsurface = np.clip(1.0 - np.abs(rn - 0.82) / 0.22, 0.0, 1.0) * np.clip(ny * 0.7 + 0.3, 0.0, 1.0) * 0.22
        rgb = np.clip(rgb + subsurface[..., None] * np.array([0.65, 0.88, 1.0], dtype=np.float32), 0.0, 1.0)

        # --- Soft floating atmosphere: drop shadow + feathered chromatic aura ---
        # Subtle offset ambient shadow underneath (lifts orb off the desktop!)
        sy = y - (0.20 + 0.02 * math.sin(t * 1.1))
        sr = np.sqrt((x * 0.88) ** 2 + (sy * 1.25) ** 2)
        shadow_a = np.exp(-((sr / (radius * 0.92)) ** 2.6)) * 0.26 * (1.0 - mask)

        # Feathered atmospheric light bleed just outside the rim (pure diffused pearlescent glow, no banding!)
        aura_dist = np.maximum(0.0, sdf)
        aura_a = np.exp(-(aura_dist * aura_dist) / (0.048 + 0.042 * lvl_e)) * (0.20 + 0.22 * lvl_e) * (1.0 - mask)
        aura_rgb = core

        # Inside orb alpha: slightly airy translucent center, glossy solid rim
        body_a = (0.84 + 0.16 * np.clip(fresnel * 1.2 + crease * 0.4, 0.0, 1.0)) * mask

        # Composite shadow + aura + orb using straight-alpha over
        bg_a = np.clip(shadow_a + aura_a, 0.0, 1.0)
        bg_rgb = np.where(
            bg_a[..., None] > 1e-4,
            (aura_rgb * aura_a[..., None] + np.array([0.04, 0.05, 0.10], dtype=np.float32) * shadow_a[..., None])
            / np.maximum(bg_a[..., None], 1e-4),
            0.0,
        )

        final_a = body_a + bg_a * (1.0 - body_a)
        final_rgb = np.where(
            final_a[..., None] > 1e-4,
            (rgb * body_a[..., None] + bg_rgb * bg_a[..., None] * (1.0 - body_a[..., None]))
            / np.maximum(final_a[..., None], 1e-4),
            0.0,
        )
        final_rgb = np.clip(final_rgb, 0.0, 1.0)
        final_a = np.clip(final_a, 0.0, 1.0)

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (final_rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (final_rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (final_rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (final_a * 255.0).astype(np.uint8)
        return out
