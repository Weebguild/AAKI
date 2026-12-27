"""Procedural dark liquid-chrome oil-slick orb shader with smooth state engine.

States:
  - idle:       Calm flowing obsidian droplet, full oil-slick iridescence
  - connecting: Liquid gathering swirl, cool silver-cyan/violet band sweep
  - listening:  Alert expansion, cool electric cyan/cobalt, audio-reactive ridges
  - thinking:   Tight swirling micro-ripples, focused amber/gold + violet sheen
  - speaking:   Peak fluid expressiveness & vivid chromatic oil-slick boost
  - muted:      Frozen sealed gunmetal sphere, 0% color, brushed silver slash
  - error:      Fractured obsidian plates, crimson/amber molten veins, broken arc
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass
class OrbParams:
    speed: float = 0.036
    scale: float = 1.00
    wobble: float = 1.00
    relief: float = 1.00
    saturation: float = 1.00
    hue_shift: float = 0.00
    cool_mix: float = 0.00
    warm_mix: float = 0.00
    muted_mix: float = 0.00
    error_mix: float = 0.00
    spec_boost: float = 1.00
    color_gain: float = 0.88


STATE_PRESETS: dict[str, OrbParams] = {
    "idle": OrbParams(
        speed=0.036, scale=1.00, wobble=1.00, relief=1.00,
        saturation=1.00, hue_shift=0.00, spec_boost=1.00, color_gain=0.88,
    ),
    "connecting": OrbParams(
        speed=0.068, scale=0.98, wobble=0.80, relief=1.08,
        saturation=0.92, hue_shift=0.22, cool_mix=0.45, spec_boost=1.18, color_gain=0.92,
    ),
    "listening": OrbParams(
        speed=0.052, scale=1.04, wobble=1.10, relief=1.12,
        saturation=1.08, hue_shift=0.32, cool_mix=0.58, spec_boost=1.22, color_gain=0.96,
    ),
    "thinking": OrbParams(
        speed=0.092, scale=1.00, wobble=0.72, relief=1.24,
        saturation=1.05, hue_shift=-0.12, warm_mix=0.58, spec_boost=1.24, color_gain=0.95,
    ),
    "speaking": OrbParams(
        speed=0.060, scale=1.03, wobble=1.20, relief=1.22,
        saturation=1.22, hue_shift=0.04, spec_boost=1.32, color_gain=1.08,
    ),
    "muted": OrbParams(
        speed=0.006, scale=0.90, wobble=0.00, relief=0.14,
        saturation=0.00, hue_shift=0.00, muted_mix=1.00, spec_boost=0.55, color_gain=0.35,
    ),
    "error": OrbParams(
        speed=0.020, scale=0.99, wobble=0.45, relief=1.45,
        saturation=0.00, hue_shift=0.00, error_mix=1.00, spec_boost=0.90, color_gain=1.00,
    ),
}


def lerp_params(cur: OrbParams, target: OrbParams, alpha: float) -> OrbParams:
    a = max(0.0, min(1.0, alpha))
    return OrbParams(
        speed=cur.speed + (target.speed - cur.speed) * a,
        scale=cur.scale + (target.scale - cur.scale) * a,
        wobble=cur.wobble + (target.wobble - cur.wobble) * a,
        relief=cur.relief + (target.relief - cur.relief) * a,
        saturation=cur.saturation + (target.saturation - cur.saturation) * a,
        hue_shift=cur.hue_shift + (target.hue_shift - cur.hue_shift) * a,
        cool_mix=cur.cool_mix + (target.cool_mix - cur.cool_mix) * a,
        warm_mix=cur.warm_mix + (target.warm_mix - cur.warm_mix) * a,
        muted_mix=cur.muted_mix + (target.muted_mix - cur.muted_mix) * a,
        error_mix=cur.error_mix + (target.error_mix - cur.error_mix) * a,
        spec_boost=cur.spec_boost + (target.spec_boost - cur.spec_boost) * a,
        color_gain=cur.color_gain + (target.color_gain - cur.color_gain) * a,
    )


def _error_double_pulse(t_wall: float) -> float:
    """Sharp double-beat ember pulse every ~2.2 seconds."""
    phase = t_wall % 2.2
    p1 = math.exp(-((phase - 0.16) / 0.085) ** 2)
    p2 = math.exp(-((phase - 0.42) / 0.070) ** 2) * 0.78
    return min(1.0, p1 + p2)


class LiquidOrbShader:
    """Vectorized real-time renderer producing crisp HiDPI RGBA uint8 frames."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.32, 1.32, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

    def render_rgba(
        self,
        t: float,
        level: float = 0.0,
        params: OrbParams | None = None,
        t_wall: float | None = None,
    ) -> np.ndarray:
        p = params or STATE_PRESETS["idle"]
        tw = t if t_wall is None else t_wall
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        lvl = min(1.0, max(0.0, float(level)))
        lvl_e = lvl * lvl * (3.0 - 2.0 * lvl)
        err_pulse = _error_double_pulse(tw) if p.error_mix > 0.01 else 0.0

        # --- Contour radius (freezes circular when muted; tense micro-tremor on error) ---
        breath = (
            0.012 * math.sin(t * 1.1) * (1.0 - p.muted_mix)
            + 0.006 * math.sin(tw * 1.25) * p.muted_mix
            + 0.082 * lvl_e * (1.0 - p.muted_mix)
        )
        wobble_amp = (0.85 + 0.14 * math.sin(t * 0.42)) * p.wobble * (1.0 + 1.05 * lvl_e)
        wobble = (
            0.028 * np.sin(3.0 * th + t * 0.54)
            + 0.020 * np.cos(4.0 * th - t * 0.42 + 1.1)
            + 0.014 * np.sin(5.0 * th + t * 0.68 + 2.3)
            + 0.008 * np.cos(6.0 * th - t * 0.82 + 0.6)
            + 0.015 * lvl_e * np.sin(7.0 * th - t * 2.2)
        )
        # Smooth spherical boundary in error state (no jagged tremor — sacred solar torus!)
        radius = (0.88 * p.scale + breath) + wobble * wobble_amp * (1.0 - p.error_mix * 0.85)
        sdf = r - radius

        # Razor-sharp anti-aliased edge (~1.6px)
        edge_w = 2.6 * (2.64 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # --- Domain-warped liquid ridges ---
        rn = np.clip(r / np.maximum(radius, 0.25), 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (rn * 0.965) ** 2))

        wx = x + 0.34 * np.sin(2.5 * y + t * 0.55) + 0.16 * np.cos(4.1 * x - t * 0.42)
        wy = y + 0.34 * np.cos(2.6 * x - t * 0.50) + 0.16 * np.sin(3.9 * y + t * 0.47)

        ridge1 = 1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.48))
        ridge2 = 1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.62 + 0.8 * ridge1))
        ridge3 = 1.0 - np.abs(np.sin(5.2 * (wx * 0.7 - wy * 0.7) + t * 0.75 + 1.3 * ridge2))

        r1 = np.power(ridge1, 1.9)
        r2 = np.power(ridge2, 2.2)
        r3 = np.power(ridge3, 2.8)

        relief_amp = p.relief * (1.0 + 0.82 * lvl_e)
        height = dome + (0.145 * r1 + 0.095 * r2 + 0.045 * r3) * relief_amp * (0.55 + 0.55 * rn)

        gy, gx = np.gradient(height)
        scale = 0.115 * self.size
        nx = -gx * scale
        ny = -gy * scale
        nz = np.ones_like(nx)
        nlen = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        nx /= nlen
        ny /= nlen
        nz /= nlen

        ndotv = np.clip(nz, 0.0, 1.0)
        fresnel_rim = np.power(1.0 - ndotv, 3.2)
        slope = np.clip(np.sqrt(nx * nx + ny * ny), 0.0, 1.0)
        ridge_mask = np.clip(np.power(slope, 1.45) * 1.18 + fresnel_rim * 0.85, 0.0, 1.0)

        # --- Deep obsidian base + oil-slick iridescence ---
        obsidian = np.array([0.015, 0.017, 0.025], dtype=np.float32)
        film = (
            1.35 * (1.0 - ndotv)
            + 0.82 * (r1 * 0.65 + r2 * 0.55 + r3 * 0.35)
            + 0.42 * (nx * 0.78 - ny * 0.62)
            + 0.14 * t
            + 0.36 * lvl_e
            + p.hue_shift
        )
        tau = 2.0 * math.pi
        irid = np.stack(
            [
                0.50 + 0.50 * np.cos(tau * (film * 1.16 + 0.02)),
                0.48 + 0.50 * np.cos(tau * (film * 1.16 + 0.36)),
                0.54 + 0.46 * np.cos(tau * (film * 1.16 + 0.64)),
            ],
            axis=-1,
        )

        # State tint steering (cool cyan/cobalt for listening/connecting; amber/violet for thinking)
        if p.cool_mix > 0.001:
            cool_pal = np.stack(
                [
                    0.18 + 0.38 * np.cos(tau * (film * 0.9 + 0.58)),
                    0.62 + 0.36 * np.cos(tau * (film * 0.9 + 0.34)),
                    0.96 + 0.04 * np.cos(tau * (film * 0.9 + 0.62)),
                ],
                axis=-1,
            )
            irid = (1.0 - p.cool_mix) * irid + p.cool_mix * cool_pal

        if p.warm_mix > 0.001:
            warm_pal = np.stack(
                [
                    0.88 + 0.12 * np.cos(tau * (film * 1.0 + 0.05)),
                    0.50 + 0.42 * np.cos(tau * (film * 1.0 + 0.18)),
                    0.78 * np.power(np.maximum(0.0, np.sin(tau * (film * 0.7 + 0.3))), 2.0),
                ],
                axis=-1,
            )
            irid = (1.0 - p.warm_mix) * irid + p.warm_mix * warm_pal

        # Apply saturation boost / desaturation
        luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        sat = 1.95 * p.saturation
        irid = np.clip(luma + (irid - luma) * sat, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.12), 0.0, 1.0)

        color_strength = np.clip(
            np.power(ridge_mask, 1.32) * (p.color_gain + 0.35 * lvl_e) + 0.02,
            0.0,
            1.0,
        )[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome sheen along steep ridge walls
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 6.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.8) * 0.48
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.82, 0.88, 0.96], dtype=np.float32), 0.0, 1.0)

        # Mirror-sharp specular streaks
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 210.0, 1.15)
        s2 = spec(0.60, 0.42, 0.68, 120.0, 0.72)
        s3 = spec(-0.22, 0.76, 0.61, 140.0, 0.68)
        s4 = spec(0.28, -0.68, 0.68, 180.0, 0.65)
        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.96, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([1.0, 0.78, 0.95], dtype=np.float32)
            + s4[..., None] * np.array([0.92, 0.96, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * p.spec_boost * (1.0 + 0.24 * lvl_e), 0.0, 1.0)

        # Outer thin anodized rim
        outer_rim = np.power(1.0 - ndotv, 4.2) * 0.65
        rgb = np.clip(rgb + outer_rim[..., None] * irid, 0.0, 1.0)

        # --- DISTINCT STATE 1: MUTED (frozen sealed gunmetal marble + silver lens slash) ---
        if p.muted_mix > 0.005:
            g_base = np.array([0.075, 0.080, 0.092], dtype=np.float32)
            gunmetal = g_base + np.power(dome, 2.2)[..., None] * np.array([0.11, 0.12, 0.14], dtype=np.float32)
            # Subtle brushed silver rim reflection
            gun_rim = np.power(1.0 - ndotv, 3.6) * 0.42
            gunmetal += gun_rim[..., None] * np.array([0.68, 0.71, 0.76], dtype=np.float32)
            gunmetal += spec(-0.46, -0.54, 0.70, 95.0, 0.55)[..., None] * np.array([0.85, 0.88, 0.92], dtype=np.float32)

            # Diagonal razor-thin brushed-silver slash across the sealed lens
            diag_dist = np.abs(x + y) / math.sqrt(2.0)
            slash_len = np.clip((radius * 0.76 - r) / 0.18, 0.0, 1.0)
            slash = np.exp(-((diag_dist / 0.026) ** 2.0)) * slash_len * 0.88
            # Tiny dark recess beside the slash so it reads as etched into glass
            slash_shadow = np.exp(-(((x + y - 0.045) / math.sqrt(2.0) / 0.032) ** 2.0)) * slash_len * 0.45
            gunmetal = np.clip(gunmetal * (1.0 - slash_shadow[..., None]) + slash[..., None] * np.array([0.88, 0.91, 0.96], dtype=np.float32), 0.0, 1.0)

            rgb = (1.0 - p.muted_mix) * rgb + p.muted_mix * gunmetal

        # --- DISTINCT STATE 2: ERROR (symmetrical solar-torus caustic + cyan core spark) ---
        if p.error_mix > 0.005:
            # 4-way mirrored symmetry creates the exact sacred-geometry hourglass torus
            ax = np.abs(x) / np.maximum(radius, 0.25)
            ay = np.abs(y) / np.maximum(radius, 0.25)
            rn_e = np.clip(r / np.maximum(radius, 0.25), 0.0, 1.0)
            phase = tw * 0.95

            # Nested glowing hyperbolic / butterfly caustic arcs curving from top/bottom poles
            # Family 1: sweeping V-funnel ribbons pinching tightly at the exact center
            v_arg = (ax * 2.2 - ay * 0.62 * (1.0 + 0.35 * rn_e)) * 3.8 + np.sin(rn_e * 7.0 - phase) * 0.55
            rib1 = np.power(np.maximum(0.0, np.cos(v_arg * math.pi * 0.5)), 12.0)

            # Family 2: concentric curved butterfly loops (dipole field lines)
            dipole = (ax * ax - ay * ay) / np.maximum(rn_e * rn_e + 0.04, 0.04)
            loop_arg = rn_e * 8.8 - 1.55 * dipole - phase * 1.15
            rib2 = np.power(np.maximum(0.0, np.cos(loop_arg * math.pi)), 14.0) * np.clip(rn_e * 1.8, 0.0, 1.0)

            # Family 3: soft swirling golden-olive lateral plasma lobes filling left & right sides
            side_mask = np.clip((ax - 0.18) / 0.55, 0.0, 1.0) * np.exp(-((rn_e - 0.70) / 0.24) ** 2.0)
            side_wave = 0.5 + 0.5 * np.sin(rn_e * 16.0 - phase * 1.4 + np.cos(ay * 8.0) * 1.8)
            side_lobe = side_mask * (0.42 + 0.58 * side_wave) * 0.78

            # Family 4: thick blazing molten-gold/amber outer torus rim
            rim_gold = np.exp(-(((rn_e - 0.925) / 0.042) ** 2.0)) * (0.95 + 0.32 * err_pulse)
            rim_red = np.exp(-(((rn_e - 0.968) / 0.028) ** 2.0)) * 0.85

            # Deep crimson/black central cavity
            deep_crimson = np.array([0.32, 0.015, 0.01], dtype=np.float32)
            fiery_red = np.array([0.98, 0.16, 0.02], dtype=np.float32)
            molten_amber = np.array([1.0, 0.58, 0.06], dtype=np.float32)
            solar_gold = np.array([1.0, 0.90, 0.16], dtype=np.float32)
            core_cyan = np.array([0.16, 0.86, 1.0], dtype=np.float32)

            # Color gradient: deep crimson inside -> fiery red -> amber -> blazing gold outside
            g_mix = np.clip((rn_e - 0.25) / 0.65, 0.0, 1.0)
            pulse_gain = 0.86 + 0.42 * err_pulse
            err_rgb = (
                deep_crimson * np.exp(-((rn_e / 0.58) ** 2.0))[..., None]
                + fiery_red * (rib2 * 0.65 + (1.0 - g_mix) * rib1 * 0.95)[..., None] * pulse_gain
                + molten_amber * (rib1 * g_mix * 1.05 + side_lobe * 0.85 + rim_red * 0.85)[..., None] * pulse_gain
                + solar_gold * (rim_gold * 1.15 + side_lobe * 0.48 + rib1 * np.power(rn_e, 1.6) * 0.65)[..., None] * pulse_gain
            )

            # Tiny piercing electric-cyan diamond spark right at the exact center
            c_dist = (ax + ay) / 0.072  # Manhattan distance -> crisp diamond!
            cyan_spark = np.exp(-(c_dist * c_dist)) * (0.95 + 0.35 * err_pulse)
            err_rgb += cyan_spark[..., None] * core_cyan * 1.25

            # Clip smoothly inside the circular orb
            err_rgb = np.clip(err_rgb, 0.0, 1.0)
            rgb = (1.0 - p.error_mix) * rgb + p.error_mix * err_rgb

        # --- Final alpha + grounded floating shadow ---
        final_a = mask
        sy = y - (0.24 + 0.015 * math.sin(tw * 1.1) * (1.0 - p.muted_mix))
        sr = np.sqrt((x * 0.90) ** 2 + (sy * 1.50) ** 2)
        shadow_a = np.exp(-((sr / (radius * 0.84)) ** 2.4)) * (0.22 - 0.06 * p.muted_mix) * (1.0 - mask)

        out_a = final_a + shadow_a * (1.0 - final_a)
        out_rgb = np.where(
            out_a[..., None] > 1e-4,
            (rgb * final_a[..., None] + np.array([0.01, 0.01, 0.02], dtype=np.float32) * shadow_a[..., None] * (1.0 - final_a[..., None]))
            / np.maximum(out_a[..., None], 1e-4),
            0.0,
        )

        # Remove broken outer arc (the solar torus itself is the unmistakable error signature!)

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (np.clip(out_rgb[..., 0], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 1] = (np.clip(out_rgb[..., 1], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 2] = (np.clip(out_rgb[..., 2], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(out_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out
