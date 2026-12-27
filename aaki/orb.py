"""Minimal frameless transparent floating orb UI for AAKI (placeholder design)."""

from __future__ import annotations

import math
import os
from typing import Any, Callable

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from aaki.config import CONFIG_PATH, MEMORY_PATH, ROUTINES_PATH, load_state, save_state


class OrbWidget(QWidget):
    """Smooth, label-free, always-on-top floating orb."""

    state_changed = Signal(str, str)
    level_changed = Signal(float)
    hotkey_toggle = Signal()
    hotkey_screen = Signal()
    wake_detected = Signal()
    timer_finished = Signal(str)

    def __init__(
        self,
        cfg: dict[str, Any],
        on_toggle: Callable[[], None],
        on_screen: Callable[[], None],
        on_mute: Callable[[], bool],
        on_wake: Callable[[], None],
        on_toggle_wake: Callable[[], bool],
        is_wake_enabled: Callable[[], bool],
        get_timer_progress: Callable[[], float | None],
        on_quit: Callable[[], None],
    ) -> None:
        super().__init__()
        self._cfg = cfg
        self._on_toggle = on_toggle
        self._on_screen = on_screen
        self._on_mute = on_mute
        self._on_wake = on_wake
        self._on_toggle_wake = on_toggle_wake
        self._is_wake_enabled = is_wake_enabled
        self._get_timer_progress = get_timer_progress
        self._on_quit = on_quit

        orb_cfg = cfg.get("orb", {}) or {}
        self._base_size = int(orb_cfg.get("size", 72))
        self._canvas = self._base_size + 44  # room for soft glow + radial timer ring
        self._idle_opacity = float(orb_cfg.get("idle_opacity", 0.72))
        self._active_opacity = float(orb_cfg.get("active_opacity", 0.96))
        self._colors = {
            "idle": "#7aa2f7",
            "connecting": "#e0af68",
            "listening": "#7dcfff",
            "speaking": "#9ece6a",
            "muted": "#565f89",
            "error": "#f7768e",
            **(orb_cfg.get("colors") or {}),
        }

        self._state = "idle"
        hk = cfg.get("hotkeys", {}) or {}
        toggle_hk = str(hk.get("toggle_voice", "alt+b")).title()
        self._tooltip = f"AAKI — Click or {toggle_hk}"
        self._level = 0.0
        self._smooth_level = 0.0
        self._phase = 0.0
        self._drag_offset: QPoint | None = None
        self._press_pos: QPoint | None = None
        self._dragged = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(self._canvas, self._canvas)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWindowOpacity(self._idle_opacity)
        self.setToolTip(self._tooltip)

        self._restore_position()

        self.state_changed.connect(self._apply_state)
        self.level_changed.connect(self._apply_level)
        self.hotkey_toggle.connect(self._on_toggle)
        self.hotkey_screen.connect(self._on_screen)
        self.wake_detected.connect(self._on_wake)
        self.timer_finished.connect(self._on_timer_done)

        self._anim = QTimer(self)
        self._anim.timeout.connect(self._tick)
        self._anim.start(33)  # ~30 FPS, negligible CPU

    def _restore_position(self) -> None:
        state = load_state()
        pos = state.get("orb_pos")
        if isinstance(pos, list) and len(pos) == 2:
            self.move(int(pos[0]), int(pos[1]))
            return
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(geo.right() - self._canvas - 28, geo.bottom() - self._canvas - 28)

    def _save_position(self) -> None:
        state = load_state()
        state["orb_pos"] = [self.x(), self.y()]
        save_state(state)

    def _apply_state(self, state: str, note: str) -> None:
        self._state = state
        self._tooltip = f"AAKI — {note}" if note else "AAKI"
        self.setToolTip(self._tooltip)
        target_opacity = self._idle_opacity if state == "idle" else self._active_opacity
        self.setWindowOpacity(target_opacity)
        self.update()

    def _apply_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, level))

    def _on_timer_done(self, label: str) -> None:
        QApplication.beep()
        self.setToolTip(f"AAKI — {label} done!")

    def _tick(self) -> None:
        self._phase += 0.08
        self._smooth_level += (self._level - self._smooth_level) * 0.28
        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        base_r = self._base_size / 2.0

        breath = 0.5 + 0.5 * math.sin(self._phase)
        if self._state == "connecting":
            pulse = 1.0 + 0.08 * breath
        elif self._state in ("listening", "speaking"):
            pulse = 1.0 + 0.04 * breath + 0.16 * self._smooth_level
        else:
            pulse = 1.0 + 0.03 * breath

        color = QColor(self._colors.get(self._state, "#7aa2f7"))

        # Soft outer glow
        glow_r = base_r * pulse + 16
        glow = QRadialGradient(cx, cy, glow_r)
        c_mid = QColor(color)
        c_mid.setAlpha(110 if self._state in ("listening", "speaking") else 65)
        c_edge = QColor(color)
        c_edge.setAlpha(0)
        glow.setColorAt(0.0, c_mid)
        glow.setColorAt(0.65, QColor(color.red(), color.green(), color.blue(), 32))
        glow.setColorAt(1.0, c_edge)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QRectF(cx - glow_r, cy - glow_r, glow_r * 2, glow_r * 2))

        # Core orb sphere
        core_r = base_r * pulse * 0.78
        core = QRadialGradient(cx - core_r * 0.28, cy - core_r * 0.28, core_r * 1.35)
        core.setColorAt(0.0, color.lighter(155))
        core.setColorAt(0.55, color)
        core.setColorAt(1.0, color.darker(190))
        p.setBrush(core)
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

        # Radial countdown timer ring (when a timer is active)
        progress = self._get_timer_progress()
        if progress is not None:
            ring_r = base_r + 10
            rect = QRectF(cx - ring_r, cy - ring_r, ring_r * 2, ring_r * 2)
            pen = QPen(QColor("#e0af68"), 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(rect, 90 * 16, -int(progress * 360 * 16))

        p.end()

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.globalPosition().toPoint()
            self._drag_offset = self._press_pos - self.frameGeometry().topLeft()
            self._dragged = False
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            pos = event.globalPosition().toPoint()
            if self._press_pos and (pos - self._press_pos).manhattanLength() > 6:
                self._dragged = True
            if self._dragged:
                self.move(pos - self._drag_offset)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._dragged:
                self._save_position()
            else:
                self._on_toggle()
            self._drag_offset = None
            self._press_pos = None

    def _show_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)

        hk = self._cfg.get("hotkeys", {}) or {}
        toggle_hk = str(hk.get("toggle_voice", "alt+b")).title()
        screen_hk = str(hk.get("voice_with_screen", "alt+shift+b")).title()

        a_toggle = QAction(f"Toggle Voice  ({toggle_hk})", menu)
        a_toggle.triggered.connect(self._on_toggle)
        menu.addAction(a_toggle)

        a_screen = QAction(f"Voice + Screen  ({screen_hk})", menu)
        a_screen.triggered.connect(self._on_screen)
        menu.addAction(a_screen)

        a_mute = QAction("Mute / Unmute Mic", menu)
        a_mute.triggered.connect(lambda: self._on_mute())
        menu.addAction(a_mute)

        wake_state = "On" if self._is_wake_enabled() else "Off"
        a_wake = QAction(f"Wake Word (AAKI): {wake_state}", menu)
        a_wake.triggered.connect(lambda: self._on_toggle_wake())
        menu.addAction(a_wake)

        menu.addSeparator()

        a_cfg = QAction("Edit config.yaml", menu)
        a_cfg.triggered.connect(lambda: os.startfile(CONFIG_PATH))
        menu.addAction(a_cfg)

        a_routines = QAction("Edit routines.yaml", menu)
        a_routines.triggered.connect(lambda: os.startfile(ROUTINES_PATH))
        menu.addAction(a_routines)

        a_mem = QAction("Edit memory.json", menu)
        a_mem.triggered.connect(lambda: os.startfile(MEMORY_PATH))
        menu.addAction(a_mem)

        menu.addSeparator()

        a_quit = QAction("Quit AAKI", menu)
        a_quit.triggered.connect(self._on_quit)
        menu.addAction(a_quit)

        menu.exec(global_pos)
