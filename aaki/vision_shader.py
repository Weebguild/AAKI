"""Procedural Vision-Mode shader inspired by gravitational lensing & magnetic flow fields.

Completely separate from aaki/orb_shader.py (which stays untouched).
Combines the full-orb fluid, alien multi-harmonic contour morphing of the speaking
state with a pitch-black void pupil, fluttering micro-filaments, domain-warped
laminar stream lines bending around the core, and expanding prismatic glass-lens
shockwave rings with real RGB chromatic aberration.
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
        core_r: np.ndarray | float,
        t: float,
        turb: float,
    ) -> np.ndarray:
        """Compute bright silvery-blue laminar flow lines bending around the void pupil."""
        # Domain-warp the streamlines so the entire interior breathes & flows like liquid
        warp_amp = 0.085 + 0.095 * turb
        wx = rx + warp_amp * np.sin(2.4 * ry + t * 0.78) + 0.045 * np.cos(3.9 * rx - t * 0.62)
        wy = ry + warp_amp * np.cos(2.5 * rx - t * 0.72) + 0.045 * np.sin(3.7 * ry + t * 0.68)

        # Potential flow around a morphing cylinder: streamlines deflect smoothly around core_r
        safe_r2 = np.maximum(rr * rr, core_r * core_r * 0.45)
        defl = 1.0 - (core_r * core_r * 1.18) / safe_r2
        stream_y = wy * defl

        # Vibrating turbulence when actively speaking/analyzing
        wave = (
            (0.022 + 0.056 * turb) * np.sin(7.8 * wx - t * 3.4 + 3.8 * wy)
            + (0.012 + 0.036 * turb) * np.cos(13.2 * wx + t * 4.8 - 6.5 * wy)
        )
        sy = stream_y + wave * np.exp(-((rr - core_r - 0.14) ** 2) / 0.22)

        # Horizontal pinch flare right along the warped equator, like magnetic poles
        equator = np.exp(-((wy * 4.2) ** 2)) * np.exp(-((rr - core_r - 0.08) ** 2) / 0.26)

        # Layered fine parallel filaments flowing left -> right
        f1 = np.power(np.abs(np.cos(sy * 34.0 + 0.7 * np.sin(wx * 2.6 - t * 1.35))), 12.0)
        f2 = np.power(np.abs(np.cos(sy * 58.0 - 0.45 * np.cos(wx * 3.8 - t * 2.1))), 16.0) * 0.76
        # Soft horizontal motion shimmer along lines
        shimmer = 0.56 + 0.44 * np.sin(wx * 5.8 - t * 2.8 + wy * 11.0)

        lines = (f1 + f2) * shimmer + equator * (0.48 + 0.72 * turb) * (
            0.55 + 0.45 * np.sin(rr * 26.0 - t * 5.4 + wx * 7.5)
        )
        return np.clip(lines, 0.0, 1.45)

    def render_rgba(
        self,
        t: float,
        level: float = 0.0,
        open_progress: float = 1.0,
    ) -> np.ndarray:
        """Render one crisp RGBA uint8 frame for Vision Mode.

        `t` should be an audio-accelerated phase (matching speaking state tempo) so
        both the alien contour wobble and interior flow surge naturally with voice.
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

        # --- Full-orb fluid alien contour morphing (matched to speaking state energy) ---
        breath = 0.014 * math.sin(t * 1.1) + 0.082 * lvl_e
        wobble_amp = (0.95 + 0.16 * math.sin(t * 0.44)) * (1.16 + 1.05 * lvl_e) * (0.35 + 0.65 * op_e)
        wobble = (
            0.028 * np.sin(3.0 * th + t * 0.56)
            + 0.020 * np.cos(4.0 * th - t * 0.44 + 1.1)
            + 0.014 * np.sin(5.0 * th + t * 0.70 + 2.3)
            + 0.008 * np.cos(6.0 * th - t * 0.84 + 0.6)
            + 0.015 * lvl_e * np.sin(7.0 * th - t * 2.2)
        )
        lens_r = (0.90 + breath) + wobble * wobble_amp
        sdf = r - lens_r

        # Normalized radial coordinate inside the undulating alien silhouette (0 center -> 1 edge)
        rn = r / np.maximum(lens_r, 0.25)

        edge_w = 2.8 * (2.64 / self.size)
        outer_mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        outer_mask = outer_mask * outer_mask * (3.0 - 2.0 * outer_mask)

        # --- Pitch-black central void pupil (organically morphs with outer contour) ---
        core_base = (0.30 + 0.028 * math.sin(t * 1.45) + 0.036 * lvl_e) * (0.15 + 0.85 * op_e)
        core_wobble = (
            0.026 * np.sin(3.0 * th - t * 0.72 + 0.5)
            + 0.018 * np.cos(4.0 * th + t * 1.05 + 1.6)
            + 0.016 * np.sin(5.0 * th - t * 1.85)
            + 0.012 * lvl_e * np.cos(7.0 * th + t * 2.7)
        )
        core_r = np.maximum(0.06, core_base + core_wobble * (0.68 + 0.92 * lvl_e) * op_e)
        core_sdf = r - core_r
        pupil_mask = np.clip((core_sdf + 0.032) / 0.064, 0.0, 1.0)
        pupil_mask = pupil_mask * pupil_mask * (3.0 - 2.0 * pupil_mask)  # 0 inside pupil, 1 outside

        # --- Morph-locked shockwave ring (expands from pupil out to flexing alien edge) ---
        core_rn = np.clip(core_r / np.maximum(lens_r, 0.25), 0.08, 0.75)
        shock_phase = (t * 0.36) % 1.0
        shock_rn = core_rn + (1.0 - core_rn) * (shock_phase ** 0.78)
        shock_env = math.sin(shock_phase * math.pi)
        shock_w = 0.058 + 0.048 * lvl_e
        shock_band = np.exp(-(((rn - shock_rn) / shock_w) ** 2.0)) * shock_env * (0.55 + 0.65 * lvl_e)

        # Radial chromatic split (red pushed outward, blue pulled inward — real glass prism!)
        ca_amt = (0.014 + 0.028 * np.power(np.clip(rn, 0.0, 1.0), 1.8) + 0.024 * shock_band) * op_e
        ux = x / r
        uy = y / r
        turb = 0.22 + 0.78 * lvl_e

        # Flex the sampled coordinates gently with the wobble so streamlines bend with the orb wall
        flex_scale = 1.0 + 0.28 * (lens_r - 0.90) * np.clip(rn, 0.0, 1.0)
        fx = x * flex_scale
        fy = y * flex_scale

        flow_r = self._flow_pattern(fx - ux * ca_amt, fy - uy * ca_amt, np.maximum(0.05, r - ca_amt), core_r, t, turb)
        flow_g = self._flow_pattern(fx, fy, r, core_r, t, turb)
        flow_b = self._flow_pattern(fx + ux * ca_amt, fy + uy * ca_amt, np.maximum(0.05, r + ca_amt), core_r, t, turb)

        # Deep electric space-obsidian background inside the lens
        base_r = np.full_like(r, 0.008)
        base_g = np.full_like(r, 0.014)
        base_b = np.full_like(r, 0.032)

        # Composite blue-white filaments with crisp chromatic fringes
        cr = base_r + flow_r * 0.72 + flow_b * 0.08
        cg = base_g + flow_g * 0.80 + flow_b * 0.14
        cb = base_b + flow_b * 1.08 + flow_g * 0.22

        # --- Prismatic glass-lens outer sapphire rim (locked directly to sdf = r - lens_r!) ---
        rim_r = np.exp(-(((sdf + 0.022 + ca_amt * 0.7) / 0.058) ** 2.0))
        rim_g = np.exp(-(((sdf + 0.032) / 0.068) ** 2.0))
        rim_b = np.exp(-(((sdf + 0.052 - ca_amt * 0.6) / 0.095) ** 2.0))

        cr += rim_r * (0.95 + 0.35 * lvl_e) * 0.75
        cg += rim_g * (0.85 + 0.30 * lvl_e) * 0.82
        cb += rim_b * (1.15 + 0.35 * lvl_e) * 1.05

        # Expanding prismatic wave ring flexing identically with the orb contour
        sr_band = np.exp(-(((rn - (shock_rn + ca_amt * 0.95)) / (shock_w * 0.75)) ** 2.0)) * shock_env
        sg_band = np.exp(-(((rn - shock_rn) / shock_w) ** 2.0)) * shock_env
        sb_band = np.exp(-(((rn - (shock_rn - ca_amt * 0.95)) / (shock_w * 1.15)) ** 2.0)) * shock_env
        s_gain = 0.42 + 0.62 * lvl_e
        cr += sr_band * s_gain * 0.95
        cg += sg_band * s_gain * 0.92
        cb += sb_band * s_gain * 1.25

        # Apply pitch-black central void pupil mask
        rgb = np.stack([cr, cg, cb], axis=-1) * pupil_mask[..., None]

        # Subtle fluttering micro-sparks drifting inside the morphing black pupil
        sp_field = (
            np.sin(fx * 42.0 + fy * 19.0 + t * 5.0)
            * np.cos(fy * 38.0 - fx * 24.0 - t * 4.2)
        )
        sparks = (
            np.power(np.maximum(0.0, sp_field), 16.0)
            * (1.0 - pupil_mask)
            * np.clip(r / np.maximum(core_r, 0.08), 0.0, 1.0)
        )
        spark_col = np.array([0.75, 0.88, 1.0], dtype=np.float32) * (0.55 + 0.65 * lvl_e)
        rgb = np.clip(rgb + sparks[..., None] * spark_col, 0.0, 1.0)

        # Crisp luminous blue-cyan ring hugging the undulating pupil edge (true living eye/lens depth)
        pupil_rim = np.exp(-(((core_sdf - 0.015) / 0.022) ** 2.0)) * (0.58 + 0.42 * lvl_e)
        rgb = np.clip(
            rgb + pupil_rim[..., None] * np.array([0.45, 0.78, 1.0], dtype=np.float32),
            0.0,
            1.0,
        )

        # Radial lens aura hugging the morphing outer rim (clean blue/cyan optical bloom)
        aura_dist = np.maximum(0.0, sdf)
        aura_a = np.exp(-(aura_dist * aura_dist) / (0.026 + 0.024 * lvl_e)) * (0.30 + 0.25 * lvl_e) * (1.0 - outer_mask)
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
