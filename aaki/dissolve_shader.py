"""Procedural 3D restless particle-lattice shader for AAKI's appear/disappear states.

Completely separate from aaki/orb_shader.py (which stays untouched).
Renders a dense latitude/longitude sphere of glowing micro-particles in AAKI's
signature dark liquid-chrome oil-slick palette: deep midnight-obsidian core,
electric cobalt/cyan sheen, iridescent violet-magenta wave folds, subtle
mint-aqua shimmer, and crisp liquid-silver specular crests.
- Disappear: `progress` 0.0 -> 1.0 (intact tense lattice scatters into thin air)
- Appear:    `progress` 1.0 -> 0.0 (scattered particles coalesce into the orb)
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
        """Render one RGBA uint8 frame of the restless oil-slick particle lattice.

        `progress`: 0.0 (intact restless mesh) -> 1.0 (fully scattered & faded out).
        """
        p = min(1.0, max(0.0, float(progress)))
        p_e = p * p * (3.0 - 2.0 * p)

        # Slow fluid rotation + restless multi-harmonic surface folds
        ry = t * 0.42
        rx = 0.34 + 0.14 * math.sin(t * 0.72)
        cy, sy = math.cos(ry), math.sin(ry)
        cx, sx = math.cos(rx), math.sin(rx)

        # Organic multi-lobed displacement (stronger as it breaks apart / coalesces)
        bx, by, bz = self._sx, self._sy, self._sz
        disp = (
            0.16 * np.sin(3.0 * self._u + 2.0 * self._v - t * 2.2)
            + 0.13 * np.cos(4.0 * self._v - 2.0 * self._u + t * 2.7)
            + 0.08 * np.sin(6.0 * bx + 5.0 * by - t * 3.8 + self._jphase * 0.25)
            + 0.06 * np.cos(7.0 * bz - 6.0 * bx + t * 4.4)
        )
        # Subtle high-frequency shimmer tremor
        tremor = 0.020 * (1.0 + 1.6 * p_e) * np.sin(t * 13.0 + self._jphase)
        rad = 0.56 + disp * (0.78 + 0.75 * p_e) + tremor

        # Scatter particles outward & drift slightly upward as progress -> 1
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
        u_v = self._u[in_bounds]
        v_v = self._v[in_bounds]

        # AAKI's signature oil-slick liquid-chrome accent palette:
        # Deep obsidian-indigo core -> electric cobalt -> violet-magenta iridescence
        # -> glowing cyan-aqua sheen -> crisp liquid-silver specular crest
        heat = np.clip(0.30 + d_v * 2.15 + (0.28 - z_v * 0.25) + 0.20 * p_e, 0.0, 1.0)
        flicker = 0.80 + 0.20 * np.sin(t * 9.0 + ph_v)
        depth_fade = np.clip((z_v + 1.15) / 1.9, 0.24, 1.0)
        fade_out = max(0.0, 1.0 - np.power(p, 1.55))

        c_obsidian = np.array([0.07, 0.10, 0.28], dtype=np.float32)
        c_violet = np.array([0.52, 0.20, 0.88], dtype=np.float32)
        c_cyan = np.array([0.14, 0.78, 1.00], dtype=np.float32)
        c_silver = np.array([0.86, 0.95, 1.00], dtype=np.float32)

        h1 = np.clip(heat / 0.40, 0.0, 1.0)[..., None]
        h2 = np.clip((heat - 0.40) / 0.32, 0.0, 1.0)[..., None]
        h3 = np.clip((heat - 0.72) / 0.28, 0.0, 1.0)[..., None]

        col = (1.0 - h1) * c_obsidian + h1 * c_violet
        col = (1.0 - h2) * col + h2 * c_cyan
        col = (1.0 - h3) * col + h3 * c_silver

        # Subtle traveling iridescent film tint (mint-aqua / soft rose-magenta glint like the orb)
        film = 0.5 + 0.5 * np.sin(2.4 * u_v - 1.8 * v_v + t * 1.65)
        irid_tint = np.stack(
            [
                0.28 + 0.42 * np.cos(6.28318 * (film * 0.6 + 0.82)),
                0.56 + 0.34 * np.cos(6.28318 * (film * 0.6 + 0.34)),
                0.90 + 0.10 * np.cos(6.28318 * (film * 0.6 + 0.62)),
            ],
            axis=-1,
        )
        col = 0.78 * col + 0.22 * irid_tint
        # Crisp pearl-silver specular spark on crest peaks
        col += (np.power(heat, 3.0) * 0.26)[..., None]

        alpha_pt = np.clip(depth_fade * flicker * fade_out * (0.74 + 0.52 * heat), 0.0, 1.0)

        fb = self._fb
        fb.fill(0.0)

        # Rich glowing particle splat (bright crisp dot + soft prismatic halo)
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
