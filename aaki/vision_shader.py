"""Procedural Vision-Mode shader inspired by gravitational lensing & magnetic flow fields.

Completely separate from aaki/orb_shader.py (which stays untouched).
Renders a pitch-black void pupil with fluttering micro-filaments, horizontal
laminar stream lines bending smoothly around the core, and expanding prismatic
glass-lens shockwave rings with real RGB chromatic aberration.
"""

from __future__ import annotations

import math

import numpy as np


class VisionLensShader:
    """Vectorized real-time HiDPI renderer for AAKI's screen-watching state."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

    def _flow_pattern(
        self,
        rx: np.ndarray,
        ry: np.ndarray,
        rr: np.ndarray,
        core_r: float,
        t: float,
        turb: float,
    ) -> np.ndarray:
        """Compute bright silvery-blue laminar flow lines bending around the void pupil."""
        # Potential flow around a cylinder: streamlines deflect smoothly around core_r
        safe_r2 = np.maximum(rr * rr, core_r * core_r * 0.45)
        defl = 1.0 - (core_r * core_r * 1.18) / safe_r2
        stream_y = ry * defl

        # Subtle vibrating turbulence when actively speaking/analyzing
        wave = (
            (0.018 + 0.048 * turb) * np.sin(8.5 * rx - t * 3.8 + 4.0 * ry)
            + (0.010 + 0.032 * turb) * np.cos(14.0 * rx + t * 5.2 - 7.0 * ry)
        )
        sy = stream_y + wave * np.exp(-((rr - core_r - 0.14) ** 2) / 0.18)

        # Horizontal pinch flare right along the equator (y ≈ 0), like magnetic poles
        equator = np.exp(-((ry * 4.6) ** 2)) * np.exp(-((rr - core_r - 0.08) ** 2) / 0.22)

        # Layered fine parallel filaments flowing left -> right
        f1 = np.power(np.abs(np.cos(sy * 36.0 + 0.6 * np.sin(rx * 2.5 - t * 1.3))), 14.0)
        f2 = np.power(np.abs(np.cos(sy * 62.0 - 0.4 * np.cos(rx * 3.8 - t * 2.1))), 18.0) * 0.72
        # Soft horizontal motion shimmer along lines
        shimmer = 0.55 + 0.45 * np.sin(rx * 6.0 - t * 2.9 + ry * 12.0)

        lines = (f1 + f2) * shimmer + equator * (0.45 + 0.65 * turb) * (
            0.55 + 0.45 * np.sin(rr * 28.0 - t * 6.0 + rx * 8.0)
        )
        return np.clip(lines, 0.0, 1.4)

    def render_rgba(
        self,
        t: float,
        level: float = 0.0,
        open_progress: float = 1.0,
    ) -> np.ndarray:
        """Render one crisp RGBA uint8 frame for Vision Mode.

        `open_progress` (0.0..1.0) animates the iris pupil opening & lens lock-in.
        """
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        op = min(1.0, max(0.0, float(open_progress)))
        op_e = op * op * (3.0 - 2.0 * op)
        lvl = min(1.0, max(0.0, float(level)))
        lvl_e = lvl * lvl * (3.0 - 2.0 * lvl)

        # Slight organic breathing & audio reactivity on the outer lens radius
        lens_r = 0.90 + 0.015 * math.sin(t * 1.35) + 0.055 * lvl_e
        # Subtle soft circular wobble (tighter & more optical than the liquid orb)
        lens_r += 0.010 * np.sin(3.0 * th + t * 0.8) + 0.012 * lvl_e * np.sin(6.0 * th - t * 2.8)
        sdf = r - lens_r

        edge_w = 2.8 * (2.64 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Pitch-black central void pupil (blooms open with open_progress) ---
        core_r = (0.31 + 0.028 * math.sin(t * 1.6) + 0.032 * lvl_e) * (0.15 + 0.85 * op_e)
        core_wobble = 0.018 * np.sin(5.0 * th - t * 1.9) + 0.012 * np.cos(8.0 * th + t * 2.6)
        core_sdf = r - (core_r + core_wobble * (0.5 + lvl_e))
        pupil_mask = np.clip((core_sdf + 0.032) / 0.064, 0.0, 1.0)
        pupil_mask = pupil_mask * pupil_mask * (3.0 - 2.0 * pupil_mask)  # 0 inside pupil, 1 outside

        # --- RGB chromatic aberration offset (stronger near rim & during shockwaves) ---
        shock_phase = (t * 0.42) % 1.0
        shock_r = core_r + (lens_r - core_r) * (shock_phase ** 0.78)
        shock_env = np.sin(shock_phase * math.pi)
        shock_w = 0.055 + 0.045 * lvl_e
        shock_band = np.exp(-(((r - shock_r) / shock_w) ** 2.0)) * shock_env * (0.55 + 0.65 * lvl_e)

        # Radial chromatic split (red pushed outward, blue pulled inward — real glass prism!)
        ca_amt = (0.014 + 0.026 * np.power(np.clip(r / lens_r, 0.0, 1.0), 1.8) + 0.022 * shock_band) * op_e
        ux = x / r
        uy = y / r
        turb = 0.16 + 0.84 * lvl_e

        flow_r = self._flow_pattern(x - ux * ca_amt, y - uy * ca_amt, np.maximum(0.05, r - ca_amt), core_r, t, turb)
        flow_g = self._flow_pattern(x, y, r, core_r, t, turb)
        flow_b = self._flow_pattern(x + ux * ca_amt, y + uy * ca_amt, np.maximum(0.05, r + ca_amt), core_r, t, turb)

        # Deep electric space-obsidian background inside the lens
        base_r = np.full_like(r, 0.008)
        base_g = np.full_like(r, 0.014)
        base_b = np.full_like(r, 0.032)

        # Composite blue-white filaments with crisp chromatic fringes
        cr = base_r + flow_r * 0.72 + flow_b * 0.08
        cg = base_g + flow_g * 0.80 + flow_b * 0.14
        cb = base_b + flow_b * 1.08 + flow_g * 0.22

        # --- Prismatic glass-lens shockwave & outer sapphire rim ---
        rim_r = np.exp(-(((r - (lens_r - 0.022 - ca_amt * 0.7)) / 0.058) ** 2.0))
        rim_g = np.exp(-(((r - (lens_r - 0.032)) / 0.068) ** 2.0))
        rim_b = np.exp(-(((r - (lens_r - 0.052 + ca_amt * 0.6)) / 0.095) ** 2.0))

        # Thick electric cobalt/cyan glass curvature band + fiery orange/red outer fringe
        cr += rim_r * (0.95 + 0.35 * lvl_e) * 0.75
        cg += rim_g * (0.85 + 0.30 * lvl_e) * 0.82
        cb += rim_b * (1.15 + 0.35 * lvl_e) * 1.05

        # Expanding prismatic wave ring (matches 00:05 / 00:13 / 00:20 in inspo_vision)
        sr_band = np.exp(-(((r - (shock_r + ca_amt * 0.9)) / (shock_w * 0.75)) ** 2.0)) * shock_env
        sg_band = np.exp(-(((r - shock_r) / shock_w) ** 2.0)) * shock_env
        sb_band = np.exp(-(((r - (shock_r - ca_amt * 0.9)) / (shock_w * 1.15)) ** 2.0)) * shock_env
        s_gain = 0.42 + 0.62 * lvl_e
        cr += sr_band * s_gain * 0.95
        cg += sg_band * s_gain * 0.92
        cb += sb_band * s_gain * 1.25

        # Apply pitch-black central void pupil mask
        rgb = np.stack([cr, cg, cb], axis=-1) * pupil_mask[..., None]

        # Subtle fluttering micro-sparks drifting inside the black pupil!
        sp_field = (
            np.sin(x * 42.0 + y * 19.0 + t * 5.2)
            * np.cos(y * 38.0 - x * 24.0 - t * 4.4)
        )
        sparks = np.power(np.maximum(0.0, sp_field), 16.0) * (1.0 - pupil_mask) * np.clip(r / max(core_r, 0.08), 0.0, 1.0)
        spark_col = np.array([0.75, 0.88, 1.0], dtype=np.float32) * (0.55 + 0.65 * lvl_e)
        rgb = np.clip(rgb + sparks[..., None] * spark_col, 0.0, 1.0)

        # Crisp luminous blue-cyan ring hugging the pupil edge (gives true eye/lens depth)
        pupil_rim = np.exp(-(((r - (core_r + 0.015)) / 0.022) ** 2.0)) * (0.58 + 0.42 * lvl_e)
        rgb = np.clip(
            rgb + pupil_rim[..., None] * np.array([0.45, 0.78, 1.0], dtype=np.float32),
            0.0,
            1.0,
        )

        # Slight radial lens aura outside the outer rim (clean blue/cyan optical bloom)
        aura_dist = np.maximum(0.0, sdf)
        aura_a = np.exp(-(aura_dist * aura_dist) / (0.024 + 0.022 * lvl_e)) * (0.30 + 0.25 * lvl_e) * (1.0 - outer_mask)
        aura_rgb = np.array([0.16, 0.56, 1.0], dtype=np.float32)

        final_a = outer_mask + aura_a * (1.0 - outer_mask)
        final_rgb = np.where(
            final_a[..., None] > 1e-4,
            (rgb * outer_mask[..., None] + aura_rgb * aura_a[..., None] * (1.0 - outer_mask[..., None]))
            / np.maximum(final_a[..., None], 1e-4),
            0.0,
        )

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (np.clip(final_rgb[..., 0], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 1] = (np.clip(final_rgb[..., 1], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 2] = (np.clip(final_rgb[..., 2], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(final_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out
