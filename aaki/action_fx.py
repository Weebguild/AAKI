"""Design 1 — Kinetic Surface Choreography for AAKI action feedback.

Applies fast (0.55-0.85s), zero-clutter liquid-chrome visual pulses directly
onto the rendered orb RGBA frame — keeping aaki/orb_shader.py untouched.
Zero cost when no action is playing.
"""

from __future__ import annotations

import math

import numpy as np

ACTION_DURATIONS: dict[str, float] = {
    "volume_up": 0.82,
    "volume_down": 0.82,
    "mute": 1.00,
    "unmute": 0.92,
    "play": 0.86,
    "pause": 0.98,
    "next": 0.74,
    "previous": 0.74,
    "brightness_up": 0.88,
    "brightness_down": 0.88,
    "dictate_start": 0.68,
    "paste": 0.88,
    "confirm": 0.82,
}


def map_tool_to_action(tool_name: str, args: dict | None = None) -> str | None:
    """Map a tool call name + args into a Design 1 visual feedback action."""
    a = args or {}
    t = tool_name.strip().lower()
    if t == "set_volume":
        act = str(a.get("action", "")).strip().lower()
        if act == "up":
            return "volume_up"
        if act == "down":
            return "volume_down"
        if act == "mute":
            return "mute"
        if act == "unmute":
            return "unmute"
        return "volume_up"
    if t == "set_brightness":
        try:
            lvl = int(a.get("level", 50))
            return "brightness_up" if lvl >= 50 else "brightness_down"
        except Exception:
            return "brightness_up"
    if t == "media_control":
        act = str(a.get("action", "")).strip().lower()
        if act == "play":
            return "play"
        if act == "pause":
            return "pause"
        if act in ("toggle", "play/pause"):
            return "play"
        if act in ("next", "skip", "seek_forward", "forward", "ff"):
            return "next"
        if act in ("previous", "prev", "back", "restart", "seek_back", "rewind"):
            return "previous"
        return "confirm"
    if t in ("clipboard_write",):
        return "paste"
    if t == "start_dictation":
        return "dictate_start"
    if t in (
        "open_app",
        "close_app",
        "open_url",
        "search_youtube",
        "snap_window",
        "open_path",
        "reminder",
        "add_note",
        "memory",
        "run_routine",
        "draft_email",
        "phone_action",
        "organize_downloads",
    ):
        return "confirm"
    return None


class ActionFX:
    """Pure-NumPy kinetic liquid-chrome overlay renderer for action feedback."""

    def __init__(self, size: int = 180) -> None:
        self.size = int(size)
        lin = np.linspace(-1.0, 1.0, self.size, dtype=np.float32)
        self._x, self._y = np.meshgrid(lin, lin)
        self._r = np.sqrt(self._x * self._x + self._y * self._y) + 1e-6

    def transform_for(self, action: str, u: float) -> tuple[float, float, float, float]:
        """Return (scale_x, scale_y, dx_frac, dy_frac) kinetic body motion."""
        env = math.sin(min(1.0, max(0.0, u)) * math.pi)
        snap = env ** 0.78
        if action == "volume_up":
            return (1.0 - 0.03 * snap, 1.0 + 0.075 * snap, 0.0, -0.045 * snap)
        if action == "volume_down":
            return (1.0 + 0.045 * snap, 1.0 - 0.065 * snap, 0.0, 0.045 * snap)
        if action == "next":
            return (1.0 + 0.08 * snap, 1.0 - 0.045 * snap, 0.075 * snap, 0.0)
        if action == "previous":
            return (1.0 + 0.08 * snap, 1.0 - 0.045 * snap, -0.075 * snap, 0.0)
        if action == "dictate_start":
            return (1.0 - 0.07 * snap, 1.0 - 0.07 * snap, 0.0, 0.0)
        if action == "pause":
            return (1.0 - 0.03 * snap, 1.0 - 0.03 * snap, 0.0, 0.0)
        if action == "play":
            return (1.0 + 0.05 * snap, 1.0 + 0.03 * snap, 0.025 * snap, 0.0)
        if action == "mute":
            return (1.0 - 0.045 * snap, 1.0 - 0.045 * snap, 0.0, 0.0)
        if action == "unmute":
            return (1.0 + 0.055 * snap, 1.0 + 0.055 * snap, 0.0, 0.0)
        if action == "paste":
            return (1.0 + 0.055 * snap, 1.0 + 0.055 * snap, 0.0, 0.0)
        if action == "confirm":
            return (1.0 + 0.04 * snap, 1.0 + 0.04 * snap, 0.0, 0.0)
        return (1.0, 1.0, 0.0, 0.0)

    def apply(self, frame: np.ndarray, action: str, u: float) -> np.ndarray:
        """Apply liquid-chrome surface sheen/wave for `action` at progress `u` (0..1)."""
        if u <= 0.0 or u >= 1.0:
            return frame
        x = self._x
        y = self._y
        r = self._r
        env = math.sin(u * math.pi)
        env_s = env ** 0.85

        rgb = frame[..., :3].astype(np.float32) / 255.0
        a = frame[..., 3].astype(np.float32) / 255.0
        inside = np.clip((a - 0.05) / 0.25, 0.0, 1.0)
        rim = np.exp(-(((r - 0.63) / 0.085) ** 2.0)) * inside

        if action == "volume_up":
            # Rising cyan-silver crest sweeping bottom -> top
            cy = 0.72 - u * 1.44
            band = np.exp(-(((y - cy) / 0.14) ** 2.0)) * env_s * inside
            rgb += band[..., None] * np.array([0.46, 0.88, 1.0], dtype=np.float32) * 0.78
            rgb += rim[..., None] * env_s * np.array([0.38, 0.84, 1.0], dtype=np.float32) * 0.34

        elif action == "volume_down":
            # Settling cool slate-cobalt wave sweeping top -> bottom
            cy = -0.72 + u * 1.44
            band = np.exp(-(((y - cy) / 0.15) ** 2.0)) * env_s * inside
            rgb *= (1.0 - 0.26 * env_s * inside[..., None])
            rgb += band[..., None] * np.array([0.42, 0.64, 0.96], dtype=np.float32) * 0.62

        elif action == "mute":
            # Freezing wave drains iridescence -> matte gunmetal + crisp diagonal silver slash
            luma = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2])[..., None]
            rgb = rgb * (1.0 - env_s * 0.88) + (luma * 0.78 + 0.04) * (env_s * 0.88)
            diag = np.abs(x + y) / math.sqrt(2.0)
            span = np.clip((0.52 * (0.25 + 0.75 * min(1.0, u / 0.38)) - r) / 0.10, 0.0, 1.0)
            slash = np.exp(-((diag / 0.026) ** 2.0)) * span * env_s * inside
            rgb += slash[..., None] * np.array([0.92, 0.95, 1.0], dtype=np.float32) * 0.95

        elif action == "unmute":
            # Silver slash melts outward from center as iridescent cyan/violet blooms back
            diag = np.abs(x + y) / math.sqrt(2.0)
            hole = np.clip((r - u * 0.68) / 0.10, 0.0, 1.0)
            slash = np.exp(-((diag / 0.024) ** 2.0)) * hole * (1.0 - u) * inside
            wave_r = u * 0.76
            bloom = np.exp(-(((r - wave_r) / 0.085) ** 2.0)) * env_s * inside
            rgb += slash[..., None] * np.array([0.90, 0.94, 1.0], dtype=np.float32) * 0.78
            rgb += bloom[..., None] * np.array([0.36, 0.90, 1.0], dtype=np.float32) * 0.72

        elif action == "play":
            # Smooth forward cyan-violet ripple sweeping left -> right
            cx = -0.78 + u * 1.56
            band = np.exp(-(((x - cx) / 0.15) ** 2.0)) * env_s * inside
            rgb += band[..., None] * np.array([0.48, 0.84, 1.0], dtype=np.float32) * 0.72
            rgb += rim[..., None] * env_s * np.array([0.62, 0.50, 1.0], dtype=np.float32) * 0.32

        elif action == "pause":
            # Calm damping + two hairline vertical silver meniscus bars etched in glass
            rgb *= (1.0 - 0.18 * env_s * inside[..., None])
            y_mask = np.clip((0.26 - np.abs(y)) / 0.08, 0.0, 1.0)
            b1 = np.exp(-(((x + 0.125) / 0.026) ** 2.0)) * y_mask
            b2 = np.exp(-(((x - 0.125) / 0.026) ** 2.0)) * y_mask
            bars = np.maximum(b1, b2) * env_s * inside
            rgb += bars[..., None] * np.array([0.90, 0.94, 1.0], dtype=np.float32) * 0.86

        elif action == "next":
            # Sharp silver specular streak whipping left -> right
            cx = -0.82 + u * 1.64
            streak = np.exp(-(((x - cx + y * 0.18) / 0.11) ** 2.0)) * env_s * inside
            rgb += streak[..., None] * np.array([0.82, 0.95, 1.0], dtype=np.float32) * 0.88

        elif action == "previous":
            # Sharp silver specular streak whipping right -> left
            cx = 0.82 - u * 1.64
            streak = np.exp(-(((x - cx - y * 0.18) / 0.11) ** 2.0)) * env_s * inside
            rgb += streak[..., None] * np.array([0.82, 0.95, 1.0], dtype=np.float32) * 0.88

        elif action == "brightness_up":
            # Soft pearl-gold exposure bloom sweeping across the dome
            glow = np.exp(-((r / 0.56) ** 2.0)) * env_s * inside
            rgb += glow[..., None] * np.array([1.0, 0.90, 0.64], dtype=np.float32) * 0.56
            rgb += rim[..., None] * env_s * np.array([1.0, 0.86, 0.52], dtype=np.float32) * 0.44

        elif action == "brightness_down":
            # Cool obsidian dimming veil across the dome
            rgb *= (1.0 - 0.46 * env_s * inside[..., None])
            rgb += rim[..., None] * env_s * np.array([0.36, 0.46, 0.72], dtype=np.float32) * 0.30

        elif action == "dictate_start":
            # Focused inward cyan-violet lens pinch
            ring_r = max(0.14, 0.66 * (1.0 - u * 0.55))
            ring = np.exp(-(((r - ring_r) / 0.065) ** 2.0)) * env_s * inside
            rgb += ring[..., None] * np.array([0.48, 0.84, 1.0], dtype=np.float32) * 0.72

        elif action == "paste":
            # Ink ripple + crisp pearl-silver edge flash on paste
            wave_r = 0.10 + u * 0.68
            ring = np.exp(-(((r - wave_r) / 0.075) ** 2.0)) * env_s * inside
            rgb += ring[..., None] * np.array([0.86, 0.96, 1.0], dtype=np.float32) * 0.82
            rgb += rim[..., None] * env_s * np.array([0.52, 0.94, 0.88], dtype=np.float32) * 0.36

        else:  # confirm (apps, links, reminders, notes, emails, snaps)
            # Subtle emerald-cyan Fresnel confirmation pulse along rim
            rgb += rim[..., None] * env_s * np.array([0.34, 0.94, 0.82], dtype=np.float32) * 0.68

        out = frame.copy()
        out[..., :3] = (np.clip(rgb, 0.0, 1.0) * 255.0).astype(np.uint8)
        return out
