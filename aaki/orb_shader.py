"""Procedural liquid-glass iridescent orb shader (NumPy, real-time, zero extra deps).

Produces a fluid, organically morphing pearlescent glass droplet with thin-film
iridescence, dark refracted rim pockets, and crisp wet specular highlights.
"""

from __future__ import annotations

import math

import numpy as np


class LiquidOrbShader:
    """Vectorized real-time renderer producing premultiplied-ready RGBA uint8 frames."""

    def __init__(self, size: int = 136) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)
        # Precompute normalized view-plane coords
        self._px = self._x
        self._py = self._y

    def render_rgba(self, t: float, level: float = 0.0) -> np.ndarray:
        """Render one RGBA uint8 frame (H, W, 4) for time `t` (seconds)."""
        x = self._px
        y = self._py
        r = self._r
        th = self._theta

        # Clamp & shape audio level (smooth organic curve)
        lvl = min(1.0, max(0.0, float(level)))
        lvl_e = lvl * lvl * (3.0 - 2.0 * lvl)  # smoothstep for silky dynamics

        # Gentle breathing + elastic expansion on voice
        breath = 0.018 * math.sin(t * 1.15) + 0.115 * lvl_e

        # --- 1. Organic morphing contour (flexes & stretches with audio) ---
        wobble_amp = (0.88 + 0.18 * math.sin(t * 0.42)) * (1.0 + 1.35 * lvl_e)
        wobble = (
            0.036 * np.sin(3.0 * th + t * 0.58)
            + 0.028 * np.cos(4.0 * th - t * 0.45 + 1.1)
            + 0.020 * np.sin(5.0 * th + t * 0.72 + 2.3)
            + 0.012 * np.cos(6.0 * th - t * 0.86 + 0.6)
            + 0.022 * lvl_e * np.sin(7.0 * th - t * 2.4)
        )
        radius = (0.91 + breath) + wobble * wobble_amp

        # Signed distance to organic edge (negative = inside)
        sdf = r - radius
        # Silky anti-aliased alpha edge
        edge_w = 0.036
        alpha = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        alpha = alpha * alpha * (3.0 - 2.0 * alpha)

        # --- 2. 3D sculpted liquid surface heightfield ---
        rn = np.clip(r / np.maximum(radius, 0.2), 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - rn * rn))

        # Liquid dimples & traveling internal waves (stronger near the rim like glass facets)
        rim_weight = np.clip(rn**1.7, 0.0, 1.0)
        q1 = np.sin(3.4 * x + 2.1 * y + t * 0.75) * np.cos(2.8 * y - 1.9 * x - t * 0.55)
        q2 = np.sin(5.2 * x - 3.6 * y - t * 0.92 + q1 * 1.4)
        q3 = np.cos(4.1 * (x * x - y * y) + 3.0 * x * y + t * 0.64)
        q4 = np.sin(6.3 * r - 4.0 * th + t * 0.85)

        wave_amp = 1.0 + 0.95 * lvl_e
        height = dome + (0.095 * q1 + 0.055 * q2 + 0.048 * q3) * (0.28 + 0.85 * rim_weight) * wave_amp
        height += (0.028 + 0.045 * lvl_e) * q4 * rim_weight

        # Surface normals via fast spatial gradient
        gy, gx = np.gradient(height)
        scale = 18.0 * (self.size / 136.0)
        nx = -gx * scale
        ny = -gy * scale
        nz = np.ones_like(nx)
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        nx /= nlen
        ny /= nlen
        nz /= nlen

        # View vector is (0, 0, 1), so N·V = nz
        ndotv = np.clip(nz, 0.0, 1.0)
        fresnel = np.power(1.0 - ndotv, 1.65)
        fresnel_sharp = np.power(1.0 - ndotv, 3.1)

        # Curvature proxy for dark liquid refraction pockets along creases
        grad_mag = np.sqrt(gx * gx + gy * gy) * (self.size / 136.0)
        crease = np.clip((grad_mag - 0.032) * 14.0, 0.0, 1.0)

        # --- 3. Pearlescent lavender / cyan / rose translucent core ---
        core_mix = np.clip(
            0.5 + 0.42 * np.sin(1.7 * x - 1.3 * y + t * 0.35 + q1 * 0.9),
            0.0,
            1.0,
        )
        core_pink = np.array([0.82, 0.68, 0.96], dtype=np.float32)   # soft opal lavender-pink
        core_blue = np.array([0.56, 0.78, 0.99], dtype=np.float32)   # icy periwinkle-cyan
        core_mint = np.array([0.58, 0.96, 0.88], dtype=np.float32)   # pale sea-glass aqua

        core = (1.0 - core_mix)[..., None] * core_blue + core_mix[..., None] * core_pink
        aqua_w = np.clip(0.5 + 0.5 * np.sin(2.4 * x + 1.8 * y - t * 0.42), 0.0, 1.0) * np.power(rn, 1.3) * 0.65
        core = (1.0 - aqua_w)[..., None] * core + aqua_w[..., None] * core_mint

        # --- 4. Thin-film chromatic iridescence (real phase interference) ---
        film_thickness = (
            1.15 * fresnel
            + 0.42 * (q1 + 0.55 * q2 + 0.4 * q3) * (0.35 + 0.9 * rim_weight)
            + 0.28 * (nx * 0.8 - ny * 0.6)
            + 0.14 * t
            + 0.34 * lvl_e
        )
        tau = 2.0 * math.pi
        # RGB phase offsets tuned for cyan / emerald / cobalt / violet / amber / coral
        irid_r = 0.52 + 0.48 * np.cos(tau * (film_thickness * 1.15 + 0.08))
        irid_g = 0.52 + 0.48 * np.cos(tau * (film_thickness * 1.15 + 0.39))
        irid_b = 0.54 + 0.46 * np.cos(tau * (film_thickness * 1.15 + 0.67))
        irid = np.stack([irid_r, irid_g, irid_b], axis=-1)

        # Boost saturation of the iridescent bands sharply for jewel-toned liquid glass
        irid_luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        irid = np.clip(irid_luma + (irid - irid_luma) * 1.85, 0.0, 1.0)
        # Increase contrast slightly so colors pop like real optical dispersion
        irid = np.clip(np.power(irid, 1.25), 0.0, 1.0)

        # Combine pearlescent core with thin-film rim dispersion
        blend_w = np.clip(0.12 + 0.92 * np.power(fresnel, 1.15) + 0.34 * crease, 0.0, 0.98)[..., None]
        rgb = (1.0 - blend_w) * core + blend_w * irid

        # Deep obsidian-teal / sapphire refraction pockets around sculpted rim folds
        pocket_col = np.array([0.02, 0.06, 0.14], dtype=np.float32)
        pocket_w = np.clip(
            fresnel_sharp * (0.58 + 0.65 * crease)
            + 0.42 * np.clip(np.sin(5.0 * th - t * 0.52 + q2 * 2.4), 0.0, 1.0) * np.power(rn, 2.3) * (0.45 + 0.7 * crease),
            0.0,
            0.88,
        )[..., None]
        rgb = (1.0 - pocket_w) * rgb + pocket_w * pocket_col

        # Vivid fiery amber/orange/coral caustic pools tucked inside rim facets
        caustic_mask = np.clip(
            np.power(np.maximum(0.0, np.cos(tau * (film_thickness * 1.22 + 0.01))), 3.8)
            * np.power(rn, 1.75)
            * (0.55 + 0.85 * crease),
            0.0,
            0.95,
        )[..., None]
        caustic_col = np.array([1.0, 0.34, 0.06], dtype=np.float32)
        rgb = np.clip(rgb + caustic_mask * caustic_col * 0.72, 0.0, 1.0)

        # Crisp, tight wet specular glints (never washes out the pearlescent core)
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.56, 0.65, 130.0, 0.85)  # razor-crisp key highlight
        s2 = spec(0.58, 0.44, 0.68, 72.0, 0.48)     # cool cyan rim glint
        s3 = spec(-0.18, 0.76, 0.62, 110.0, 0.50)   # wet bottom catchlight
        spec_col = (
            s1[..., None] * np.array([1.0, 0.99, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.55, 0.96, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([1.0, 0.85, 0.96], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_col * (1.0 + 0.32 * lvl_e), 0.0, 1.0)

        # Tiny luminous outer hairline edge that blooms gently with voice
        hairline = np.clip(1.0 - np.abs(sdf + 0.014) / (0.035 + 0.028 * lvl_e), 0.0, 1.0) * (0.25 + 0.45 * lvl_e)
        rgb = np.clip(rgb + hairline[..., None] * irid, 0.0, 1.0)

        # Subtle translucency in the center, solid glossy glass at the rim
        body_alpha = 0.86 + 0.14 * np.clip(fresnel + crease * 0.5, 0.0, 1.0)
        final_a = np.clip(alpha * body_alpha, 0.0, 1.0)

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (final_a * 255.0).astype(np.uint8)
        return out
