"""Procedural dark liquid-chrome oil-slick iridescent orb shader (NumPy, HiDPI).

Aesthetic: deep obsidian mercury-glass basins sculpted by swirling liquid ridges,
vivid oil-slick thin-film iridescence (magenta / violet / cyan / gold / orange)
hugging every ridge and rim, and razor-sharp mirror-chrome specular streaks.
Audio-reactive and zero extra dependencies.
"""

from __future__ import annotations

import math

import numpy as np


class LiquidOrbShader:
    """Vectorized real-time renderer producing crisp HiDPI RGBA uint8 frames."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.26, 1.26, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6
        self._theta = np.arctan2(self._y, self._x)

    def _radius_field(self, th: np.ndarray, t: float, lvl_e: float) -> np.ndarray:
        breath = 0.012 * math.sin(t * 1.1) + 0.085 * lvl_e
        wobble_amp = (0.85 + 0.14 * math.sin(t * 0.42)) * (1.0 + 1.10 * lvl_e)
        wobble = (
            0.028 * np.sin(3.0 * th + t * 0.54)
            + 0.020 * np.cos(4.0 * th - t * 0.42 + 1.1)
            + 0.014 * np.sin(5.0 * th + t * 0.68 + 2.3)
            + 0.008 * np.cos(6.0 * th - t * 0.82 + 0.6)
            + 0.015 * lvl_e * np.sin(7.0 * th - t * 2.2)
        )
        return (0.90 + breath) + wobble * wobble_amp

    def render_rgba(self, t: float, level: float = 0.0) -> np.ndarray:
        """Render one crisp RGBA uint8 frame (H, W, 4) for time `t` (seconds)."""
        x = self._x
        y = self._y
        r = self._r
        th = self._theta

        lvl = min(1.0, max(0.0, float(level)))
        lvl_e = lvl * lvl * (3.0 - 2.0 * lvl)

        radius = self._radius_field(th, t, lvl_e)
        sdf = r - radius

        # --- Razor-sharp anti-aliased edge (~1.6px) ---
        edge_w = 2.6 * (2.52 / self.size)
        mask = np.clip((edge_w * 0.5 - sdf) / edge_w, 0.0, 1.0)
        mask = mask * mask * (3.0 - 2.0 * mask)

        # --- Domain-warped swirling liquid ridges (obsidian basins + sharp crests) ---
        rn = np.clip(r / np.maximum(radius, 0.25), 0.0, 1.0)
        dome = np.sqrt(np.maximum(0.0, 1.0 - (rn * 0.965) ** 2))

        # Two-stage domain warp creates authentic flowing oil-slick craters & veins
        wx = x + 0.34 * np.sin(2.5 * y + t * 0.55) + 0.16 * np.cos(4.1 * x - t * 0.42)
        wy = y + 0.34 * np.cos(2.6 * x - t * 0.50) + 0.16 * np.sin(3.9 * y + t * 0.47)

        # Smooth flowing ridges: 1 - |sin| makes sculpted glassy crests over dark valleys
        ridge1 = 1.0 - np.abs(np.sin(2.7 * wx + 1.9 * wy + t * 0.48))
        ridge2 = 1.0 - np.abs(np.cos(3.6 * wy - 2.4 * wx - t * 0.62 + 0.8 * ridge1))
        ridge3 = 1.0 - np.abs(np.sin(5.2 * (wx * 0.7 - wy * 0.7) + t * 0.75 + 1.3 * ridge2))

        # Sharpen ridge crests for crisp liquid-chrome folds
        r1 = np.power(ridge1, 1.9)
        r2 = np.power(ridge2, 2.2)
        r3 = np.power(ridge3, 2.8)

        relief_amp = 1.0 + 0.85 * lvl_e
        height = dome + (0.145 * r1 + 0.095 * r2 + 0.045 * r3) * relief_amp * (0.55 + 0.55 * rn)

        # High-precision surface normals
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
        fresnel = np.power(1.0 - ndotv, 1.75)
        fresnel_rim = np.power(1.0 - ndotv, 3.2)

        # Ridge slope magnitude — oil-slick iridescence hugs the slopes & crests!
        slope = np.clip(np.sqrt(nx * nx + ny * ny), 0.0, 1.0)
        ridge_mask = np.clip(np.power(slope, 1.45) * 1.18 + fresnel_rim * 0.85, 0.0, 1.0)

        # --- Deep obsidian / black mercury base ---
        obsidian = np.array([0.015, 0.017, 0.025], dtype=np.float32)

        # --- Vivid oil-slick / anodized thin-film interference spectrum ---
        film = (
            1.35 * (1.0 - ndotv)
            + 0.82 * (r1 * 0.65 + r2 * 0.55 + r3 * 0.35)
            + 0.42 * (nx * 0.78 - ny * 0.62)
            + 0.14 * t
            + 0.36 * lvl_e
        )
        tau = 2.0 * math.pi
        # Tuned for violet -> magenta -> electric orange/gold -> cyan -> emerald
        irid_r = 0.50 + 0.50 * np.cos(tau * (film * 1.16 + 0.02))
        irid_g = 0.48 + 0.50 * np.cos(tau * (film * 1.16 + 0.36))
        irid_b = 0.54 + 0.46 * np.cos(tau * (film * 1.16 + 0.64))
        irid = np.stack([irid_r, irid_g, irid_b], axis=-1)

        # Push saturation & contrast for electric chrome-foil richness
        luma = (0.299 * irid[..., 0] + 0.587 * irid[..., 1] + 0.114 * irid[..., 2])[..., None]
        irid = np.clip(luma + (irid - luma) * 1.95, 0.0, 1.0)
        irid = np.clip(np.power(irid, 1.12), 0.0, 1.0)

        # Deep jet-black obsidian valleys with electric rainbow oil-slick ridges
        color_strength = np.clip(np.power(ridge_mask, 1.35) * (0.85 + 0.35 * lvl_e) + 0.02, 0.0, 1.0)[..., None]
        rgb = obsidian + irid * color_strength

        # Liquid-silver chrome sheen along steep ridge walls
        chrome_band = np.clip(np.power(np.maximum(0.0, np.cos(tau * (film * 0.85))), 6.0), 0.0, 1.0)
        chrome_w = chrome_band * np.power(slope, 1.8) * 0.48
        rgb = np.clip(rgb + chrome_w[..., None] * np.array([0.82, 0.88, 0.96], dtype=np.float32), 0.0, 1.0)

        # --- Mirror-sharp liquid mercury specular streaks ---
        def spec(lx: float, ly: float, lz: float, power: float, strength: float) -> np.ndarray:
            ln = math.sqrt(lx * lx + ly * ly + lz * lz)
            hx, hy, hz = lx / ln, ly / ln, (lz / ln) + 1.0
            hn = math.sqrt(hx * hx + hy * hy + hz * hz)
            ndoth = np.clip((nx * hx + ny * hy + nz * hz) / hn, 0.0, 1.0)
            return np.power(ndoth, power) * strength

        s1 = spec(-0.52, -0.58, 0.63, 210.0, 1.15)  # razor-crisp white chrome glint
        s2 = spec(0.60, 0.42, 0.68, 120.0, 0.72)    # cool electric cyan bounce
        s3 = spec(-0.22, 0.76, 0.61, 140.0, 0.68)   # warm magenta/gold lower glint
        s4 = spec(0.28, -0.68, 0.68, 180.0, 0.65)   # secondary top rim spark

        spec_rgb = (
            s1[..., None] * np.array([1.0, 1.0, 1.0], dtype=np.float32)
            + s2[..., None] * np.array([0.62, 0.96, 1.0], dtype=np.float32)
            + s3[..., None] * np.array([1.0, 0.78, 0.95], dtype=np.float32)
            + s4[..., None] * np.array([0.92, 0.96, 1.0], dtype=np.float32)
        )
        rgb = np.clip(rgb + spec_rgb * (1.0 + 0.25 * lvl_e), 0.0, 1.0)

        # Crisp thin anodized rim highlight right at the outer silhouette
        outer_rim = np.power(1.0 - ndotv, 4.2) * 0.65
        rgb = np.clip(rgb + outer_rim[..., None] * irid, 0.0, 1.0)

        # Solid dense obsidian liquid drop (no milky/cloudy wash!)
        final_a = mask

        # Tiny grounded floating shadow slightly underneath
        sy = y - (0.24 + 0.015 * math.sin(t * 1.1))
        sr = np.sqrt((x * 0.90) ** 2 + (sy * 1.50) ** 2)
        shadow_a = np.exp(-((sr / (radius * 0.84)) ** 2.4)) * 0.22 * (1.0 - mask)

        out_a = final_a + shadow_a * (1.0 - final_a)
        out_rgb = np.where(
            out_a[..., None] > 1e-4,
            (rgb * final_a[..., None] + np.array([0.01, 0.01, 0.02], dtype=np.float32) * shadow_a[..., None] * (1.0 - final_a[..., None]))
            / np.maximum(out_a[..., None], 1e-4),
            0.0,
        )

        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0] = (np.clip(out_rgb[..., 0], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 1] = (np.clip(out_rgb[..., 1], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 2] = (np.clip(out_rgb[..., 2], 0.0, 1.0) * 255.0).astype(np.uint8)
        out[..., 3] = (np.clip(out_a, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out
