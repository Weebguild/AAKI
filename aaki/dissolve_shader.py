"""Procedural 3D restless particle-lattice shader for AAKI's disappear/dissolve state.

Completely separate from aaki/orb_shader.py (which stays untouched).
Renders a dense latitude/longitude sphere of glowing micro-particles deformed by
agitated asymmetric waves: deep indigo-violet center warming across folded crests
into magenta, crimson, fiery ember-red, and glowing amber-orange. As `progress`
advances (0.0 -> 1.0), the lattice breaks apart and scatters into thin air.
"""

from __future__ import annotations

import math

import numpy as np


class DissolveParticleShader:
    """Fast vectorized 3D particle-mesh sphere renderer producing RGBA uint8 frames."""

    def __init__(self, size: int = 180, lat_count: int = 44, lon_count: int = 66) -> None:
        self.size = int(size)
        # Precompute unit sphere lattice (lat x lon)
        u = np.linspace(0.08, math.pi - 0.08, lat_count, dtype=np.float32)
        v = np.linspace(0.0, 2.0 * math.pi, lon_count, endpoint=False, dtype=np.float32)
        uu, vv = np.meshgrid(u, v, indexing="ij")
        self._sx = (np.sin(uu) * np.cos(vv)).ravel()
        self._sy = (np.cos(uu)).ravel()
        self._sz = (np.sin(uu) * np.sin(vv)).ravel()
        self._u = uu.ravel()
        self._v = vv.ravel()

        # Deterministic per-particle jitter directions for organic restless scatter
        rng = np.random.default_rng(42)
        jitter = rng.normal(0.0, 1.0, (self._sx.size, 3)).astype(np.float32)
        jnorm = np.linalg.norm(jitter, axis=1, keepdims=True) + 1e-6
        self._jdir = jitter / jnorm
        self._jphase = rng.uniform(0.0, 2.0 * math.pi, self._sx.size).astype(np.float32)
        self._jamp = rng.uniform(0.45, 1.35, self._sx.size).astype(np.float32)

        self._fb = np.zeros((self.size, self.size, 4), dtype=np.float32)
        self._out = np.empty((self.size, self.size, 4), dtype=np.uint8)

    def render_rgba(self, t: float, progress: float = 0.0) -> np.ndarray:
        """Render one RGBA uint8 frame of the restless particle lattice.

        `progress`: 0.0 (tense intact restless mesh) -> 1.0 (fully scattered & faded out).
        """
        p = min(1.0, max(0.0, float(progress)))
        p_e = p * p * (3.0 - 2.0 * p)

        # Slow uneasy rotation + restless agitated multi-harmonic surface folds
        ry = t * 0.42
        rx = 0.34 + 0.14 * math.sin(t * 0.72)
        cy, sy = math.cos(ry), math.sin(ry)
        cx, sx = math.cos(rx), math.sin(rx)

        # Tense, uncomfortable multi-lobed displacement (stronger as it breaks apart)
        bx, by, bz = self._sx, self._sy, self._sz
        disp = (
            0.16 * np.sin(3.0 * self._u + 2.0 * self._v - t * 2.2)
            + 0.13 * np.cos(4.0 * self._v - 2.0 * self._u + t * 2.7)
            + 0.08 * np.sin(6.0 * bx + 5.0 * by - t * 3.8 + self._jphase * 0.25)
            + 0.06 * np.cos(7.0 * bz - 6.0 * bx + t * 4.4)
        )
        # Subtle high-frequency nervous tremor
        tremor = 0.022 * (1.0 + 1.8 * p_e) * np.sin(t * 14.0 + self._jphase)
        rad = 0.56 + disp * (0.78 + 0.75 * p_e) + tremor

        # Scatter particles outward & drift slightly upward/sideways as progress -> 1
        scatter = (p ** 1.45) * 0.55 * self._jamp
        px = bx * rad + self._jdir[:, 0] * scatter
        py = by * rad + self._jdir[:, 1] * scatter - (p ** 1.6) * 0.08
        pz = bz * rad + self._jdir[:, 2] * scatter

        # Rotate 3D points
        x1 = px * cy + pz * sy
        z1 = -px * sy + pz * cy
        y2 = py * cx - z1 * sx
        z2 = py * sx + z1 * cx

        # Perspective projection to pixel coordinates
        persp = 2.35 / (2.35 - z2 * 0.72)
        half = self.size * 0.5
        scale = self.size * 0.44
        ix = np.rint(half + x1 * persp * scale).astype(np.int32)
        iy = np.rint(half + y2 * persp * scale).astype(np.int32)

        in_bounds = (ix >= 1) & (ix < self.size - 1) & (iy >= 1) & (iy < self.size - 1)
        ix = ix[in_bounds]
        iy = iy[in_bounds]
        z_v = z2[in_bounds]
        d_v = disp[in_bounds]
        ph_v = self._jphase[in_bounds]

        # Color ramp matching reference:
        # Deep indigo-violet core -> magenta -> crimson -> fiery red -> glowing orange-amber crests
        heat = np.clip(0.32 + d_v * 2.1 + (0.28 - z_v * 0.25) + 0.22 * p_e, 0.0, 1.0)
        # Flicker subtly for restless energy
        flicker = 0.78 + 0.22 * np.sin(t * 9.5 + ph_v)
        depth_fade = np.clip((z_v + 1.15) / 1.9, 0.22, 1.0)
        fade_out = max(0.0, 1.0 - np.power(p, 1.55))

        # Smooth 4-stop gradient: indigo (0.0) -> crimson-magenta (0.42) -> fiery red (0.72) -> amber-gold (1.0)
        c_indigo = np.array([0.22, 0.10, 0.52], dtype=np.float32)
        c_magenta = np.array([0.86, 0.10, 0.34], dtype=np.float32)
        c_red = np.array([1.00, 0.22, 0.04], dtype=np.float32)
        c_amber = np.array([1.00, 0.72, 0.14], dtype=np.float32)

        h1 = np.clip(heat / 0.42, 0.0, 1.0)[..., None]
        h2 = np.clip((heat - 0.42) / 0.30, 0.0, 1.0)[..., None]
        h3 = np.clip((heat - 0.72) / 0.28, 0.0, 1.0)[..., None]

        col = (1.0 - h1) * c_indigo + h1 * c_magenta
        col = (1.0 - h2) * col + h2 * c_red
        col = (1.0 - h3) * col + h3 * c_amber
        # Hot bright tip near crest peaks
        col += (np.power(heat, 3.0) * 0.25)[..., None]

        alpha_pt = np.clip(depth_fade * flicker * fade_out * (0.72 + 0.55 * heat), 0.0, 1.0)

        fb = self._fb
        fb.fill(0.0)

        # Rich glowing particle splat (bright crisp dot + soft ember halo)
        for dy, dx, wt in ((0, 0, 1.0), (0, 1, 0.72), (1, 0, 0.72), (0, -1, 0.45), (-1, 0, 0.45)):
            wa = alpha_pt * wt
            np.maximum.at(fb[..., 0], (iy + dy, ix + dx), col[:, 0] * wa)
            np.maximum.at(fb[..., 1], (iy + dy, ix + dx), col[:, 1] * wa)
            np.maximum.at(fb[..., 2], (iy + dy, ix + dx), col[:, 2] * wa)
            np.maximum.at(fb[..., 3], (iy + dy, ix + dx), wa)

        # Un-premultiply slightly for clean alpha compositing on both dark & light wallpapers
        a_safe = np.maximum(fb[..., 3:4], 1e-4)
        rgb = np.where(fb[..., 3:4] > 1e-4, fb[..., :3] / a_safe, 0.0)
        np.clip(rgb, 0.0, 1.0, out=rgb)
        np.clip(fb[..., 3], 0.0, 1.0, out=fb[..., 3])

        out = self._out
        out[..., 0] = (rgb[..., 0] * 255.0).astype(np.uint8)
        out[..., 1] = (rgb[..., 1] * 255.0).astype(np.uint8)
        out[..., 2] = (rgb[..., 2] * 255.0).astype(np.uint8)
        out[..., 3] = (fb[..., 3] * 255.0).astype(np.uint8)
        return out
