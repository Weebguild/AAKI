"""Frameless transparent floating HiDPI orb UI for AAKI."""

from __future__ import annotations

import ctypes
import math
import time
from typing import Any, Callable

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

import numpy as np

from aaki.action_fx import ACTION_DURATIONS, ActionFX
from aaki.config import CONFIG_PATH, MEMORY_PATH, ROOT_DIR, ROUTINES_PATH, load_state, save_state
from aaki.dictation_shader import AsciiDictationShader
from aaki.dissolve_shader import MetaballTransitionShader
from aaki.orb_shader import STATE_PRESETS, LiquidOrbShader, OrbParams, lerp_params
from aaki.timer_shader import TimerLensShader
from aaki.vision_shader import VisionLensShader


class OrbWidget(QWidget):
    """Smooth, label-free, always-on-top floating orb."""

    state_changed = Signal(str, str)
    level_changed = Signal(float)
    hotkey_toggle = Signal()
    hotkey_screen = Signal()
    hotkey_dictate = Signal()
    chime_requested = Signal()
    wake_detected = Signal()
    timer_finished = Signal(str)
    pin_changed = Signal(bool)
    ghost_changed = Signal(bool)
    hide_requested = Signal()
    vision_changed = Signal(bool)
    dictation_changed = Signal(bool)
    preview_requested = Signal(str, float)
    action_triggered = Signal(str)

    def __init__(
        self,
        cfg: dict[str, Any],
        on_toggle: Callable[[], None],
        on_screen: Callable[[], None],
        on_dictate: Callable[[], None],
        on_mute: Callable[[], bool],
        on_wake: Callable[[], None],
        on_toggle_wake: Callable[[], bool],
        is_wake_enabled: Callable[[], bool],
        on_toggle_vision: Callable[[bool], None],
        on_force_sleep: Callable[[], None] | None = None,
        get_timer_progress: Callable[[], float | None] = lambda: None,
        get_timer_remaining: Callable[[], tuple[float, float] | None] = lambda: None,
        get_timer_meta: Callable[[], tuple[bool, str, float]] | None = None,
        on_quit: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__()
        self._cfg = cfg
        self._on_toggle = on_toggle
        self._on_screen = on_screen
        self._on_dictate = on_dictate
        self._on_mute = on_mute
        self._on_wake = on_wake
        self._on_toggle_wake = on_toggle_wake
        self._is_wake_enabled = is_wake_enabled
        self._on_toggle_vision = on_toggle_vision
        self._on_force_sleep = on_force_sleep or (lambda: None)
        self._get_timer_progress = get_timer_progress
        self._get_timer_remaining = get_timer_remaining
        self._get_timer_meta = get_timer_meta or (lambda: (False, "", 0.0))
        self._on_quit = on_quit

        orb_cfg = cfg.get("orb", {}) or {}
        self._base_size = int(orb_cfg.get("size", 88))
        self._canvas = self._base_size + 44
        self._idle_opacity = float(orb_cfg.get("idle_opacity", 1.0))
        self._auto_hide = bool(orb_cfg.get("auto_hide", True))
        self._auto_hide_s = float(orb_cfg.get("auto_hide_s", 4.0))
        self._pinned = not self._auto_hide
        self._dpr = max(1.0, float(QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0))
        render_size = min(140, int(round(self._canvas * self._dpr)))
        self._shader = LiquidOrbShader(size=render_size)
        self._vision_shader = VisionLensShader(size=render_size)
        self._timer_shader = TimerLensShader(size=render_size)
        self._dissolve_shader = MetaballTransitionShader(size=render_size)
        self._dictation_shader = AsciiDictationShader(size=render_size)
        self._action_fx = ActionFX(size=render_size)
        self._fx_action: str = ""
        self._fx_start: float = 0.0
        self._fx_dur: float = 0.65
        self._params = OrbParams(**STATE_PRESETS["idle"].__dict__)
        self._t = 0.0
        self._t_wall = 0.0
        self._vision_active = False
        self._vision_mix = 0.0  # 0.0 = normal liquid-chrome orb, 1.0 = vision lens
        self._dictation_active = False
        self._dictation_mix = 0.0  # 0.0 = normal orb, 1.0 = monochrome ASCII dictation orb
        self._timer_mix = 0.0   # 0.0 = normal orb, 1.0 = fisheye glass timer
        self._timer_hold_until = 0.0
        self._last_timer_total = 1.0
        self._timer_impulse = 0.0
        self._preview_state: str = ""
        self._preview_until: float = 0.0
        self._preview_start: float = 0.0
        self._preview_dur: float = 10.0

        # Smooth 60 FPS ferrofluid show/hide animation state
        self._vis = 1.0             # 0.0 (hidden) .. 1.0 (fully visible)
        self._vis_dir = 0           # +1 appearing, -1 hiding, 0 settled
        self._vis_elapsed = 0.0
        self._hovering = False
        self._menu_open = False
        self._ghost = bool(load_state().get("ghost_mode", False))
        self._wake_pulse = 0.0
        self._idle_since: float | None = time.monotonic()
        self._base_pos = QPoint(0, 0)

        self._state = "idle"
        hk = cfg.get("hotkeys", {}) or {}
        toggle_hk = str(hk.get("toggle_voice", "ctrl+space")).title()
        self._tooltip = f"AAKI — Click or {toggle_hk}"
        self._level = 0.0
        self._smooth_level = 0.0
        self._drag_offset: QPoint | None = None
        self._press_pos: QPoint | None = None
        self._dragged = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self._canvas, self._canvas)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setWindowOpacity(self._idle_opacity)
        self.setToolTip(self._tooltip)

        self._restore_position()
        self._base_pos = QPoint(self.x(), self.y())

        self.state_changed.connect(self._apply_state)
        self.level_changed.connect(self._apply_level)
        self.hotkey_toggle.connect(self._on_hotkey_toggle)
        self.hotkey_screen.connect(self._on_hotkey_screen)
        self.hotkey_dictate.connect(self._on_hotkey_dictate)
        self.chime_requested.connect(self._play_alert_sound)
        self.wake_detected.connect(self._on_wake_show)
        self.timer_finished.connect(self._on_timer_done)
        self.pin_changed.connect(self.set_pinned)
        self.ghost_changed.connect(self.set_ghost_mode)
        self.hide_requested.connect(self.hide_now)
        self.vision_changed.connect(self.set_vision_active)
        self.dictation_changed.connect(self.set_dictation_active)
        self.preview_requested.connect(self.start_preview)
        self.action_triggered.connect(self.trigger_action)

        self._anim = QTimer(self)
        self._anim.timeout.connect(self._tick)
        self._anim.start(33)  # ~30 FPS when visible; stopped (0% CPU) when hidden

        self._hide_poll = QTimer(self)
        self._hide_poll.timeout.connect(self._check_auto_hide)
        self._hide_poll.start(400)

        self._setup_tray()
        self._setup_sounds()
        if self._ghost:
            QTimer.singleShot(0, lambda: self._apply_ghost_flags(True))

    def _screen_for_point(self, pt: QPoint) -> Any:
        for scr in QApplication.screens():
            if scr.geometry().contains(pt):
                return scr
        return QApplication.primaryScreen()

    def _clamp_and_snap(self, x: int, y: int, snap: bool = False, snap_dist: int = 44, margin: int = 24) -> QPoint:
        cx = x + self._canvas // 2
        cy = y + self._canvas // 2
        screen = self._screen_for_point(QPoint(cx, cy))
        if not screen:
            return QPoint(x, y)
        geo = screen.availableGeometry()
        min_x = geo.left() + margin
        max_x = max(min_x, geo.right() - self._canvas - margin)
        min_y = geo.top() + margin
        max_y = max(min_y, geo.bottom() - self._canvas - margin)
        nx = max(min_x, min(max_x, x))
        ny = max(min_y, min(max_y, y))
        if snap:
            if abs(nx - min_x) <= snap_dist:
                nx = min_x
            elif abs(nx - max_x) <= snap_dist:
                nx = max_x
            if abs(ny - min_y) <= snap_dist:
                ny = min_y
            elif abs(ny - max_y) <= snap_dist:
                ny = max_y
        return QPoint(int(nx), int(ny))

    def _restore_position(self) -> None:
        state = load_state()
        pos = state.get("orb_pos")
        if isinstance(pos, list) and len(pos) == 2:
            self.move(self._clamp_and_snap(int(pos[0]), int(pos[1]), snap=False))
            return
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(geo.right() - self._canvas - 24, geo.bottom() - self._canvas - 24)

    def _save_position(self) -> None:
        state = load_state()
        state["orb_pos"] = [self.x(), self.y()]
        save_state(state)

    def _apply_state(self, state: str, note: str) -> None:
        self._state = state
        self._tooltip = f"AAKI — {note}" if note else "AAKI"
        self.setToolTip(self._tooltip)
        if state == "idle":
            self._idle_since = time.monotonic()
        else:
            self._idle_since = None
            self.appear()
        self.update()

    def _on_hotkey_toggle(self) -> None:
        self.appear()
        self._on_toggle()

    def _on_hotkey_screen(self) -> None:
        self.appear()
        self._on_screen()

    def _on_hotkey_dictate(self) -> None:
        self.appear()
        self._on_dictate()

    def _on_wake_show(self) -> None:
        self._wake_pulse = 1.0
        self.appear()
        self._on_wake()

    def _apply_ghost_flags(self, enabled: bool) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, bool(enabled))
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            gwl_exstyle = -20
            ws_ex_layered = 0x00080000
            ws_ex_transparent = 0x00000020
            style = user32.GetWindowLongW(hwnd, gwl_exstyle)
            if enabled:
                style |= ws_ex_layered | ws_ex_transparent
            else:
                style &= ~ws_ex_transparent
            user32.SetWindowLongW(hwnd, gwl_exstyle, style)
        except Exception:
            pass
        if self._vis_dir == 0:
            self.setWindowOpacity(0.72 if enabled else self._idle_opacity)

    def set_ghost_mode(self, enabled: bool) -> None:
        self._ghost = bool(enabled)
        state = load_state()
        state["ghost_mode"] = self._ghost
        save_state(state)
        self._apply_ghost_flags(self._ghost)
        self.update()

    def is_ghost_mode(self) -> bool:
        return self._ghost

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)
        if self._pinned:
            self._idle_since = None
            self.appear()
        elif self._state == "idle":
            self._idle_since = time.monotonic()

    def hide_now(self) -> None:
        """Unpin and dissolve immediately into the background."""
        self._pinned = False
        self._vision_active = False
        self._idle_since = None
        self.dissolve()

    def set_vision_active(self, active: bool) -> None:
        self._vision_active = bool(active)
        if self._vision_active:
            self._idle_since = None
            self.appear()
        self.update()

    def set_dictation_active(self, active: bool) -> None:
        self._dictation_active = bool(active)
        if self._dictation_active:
            self._idle_since = None
            self.appear()
        self.update()

    def is_pinned(self) -> bool:
        return self._pinned

    def appear(self) -> None:
        """Materialize smoothly from below without stealing focus."""
        if not self.isVisible():
            self._vis = 0.0
            self.move(self._base_pos)
            self.show()
        if not self._anim.isActive():
            self._anim.start(20)
        if self._vis < 0.99 or self._vis_dir == -1:
            self._vis_dir = 1
            self._vis_elapsed = 0.0

    def dissolve(self) -> None:
        """Close live voice first, then dissolve via the 60 FPS ferrofluid shader."""
        # Ironclad Alexa guarantee: never keep Gemini Live open while orb is hidden!
        self._on_force_sleep()
        if not self.isVisible():
            return
        if self._vis_dir != -1:
            self._vis_dir = -1
            self._vis_elapsed = 0.0

    def trigger_action(self, action: str) -> None:
        """Play a brief Design 1 kinetic surface choreography pulse on the orb."""
        act = action.strip().lower()
        if not act:
            return
        self._fx_action = act
        self._fx_start = time.monotonic()
        self._fx_dur = ACTION_DURATIONS.get(act, 0.62)
        if act == "paste":
            self._dictation_shader.trigger_paste(self._t_wall)
        self.appear()
        self.update()

    def start_preview(self, state: str, seconds: float = 10.0) -> None:
        """Visually simulate any orb state for `seconds` without changing real behavior."""
        st = state.strip().lower()
        dur = max(1.0, min(30.0, float(seconds)))
        now = time.monotonic()
        self._preview_state = st
        self._preview_start = now
        self._preview_dur = dur
        self._preview_until = now + dur
        self._idle_since = None
        self.appear()
        self.update()

    def _can_auto_hide(self) -> bool:
        if (
            not self._auto_hide
            or self._pinned
            or self._vision_active
            or self._vision_mix > 0.02
            or self._timer_mix > 0.02
            or time.monotonic() < self._timer_hold_until
            or time.monotonic() < self._preview_until
        ):
            return False
        if self._state != "idle":
            return False
        if self._hovering or self._menu_open:
            return False
        if self._get_timer_progress() is not None:
            return False
        return True

    def _check_auto_hide(self) -> None:
        if not self._can_auto_hide():
            if self._state == "idle":
                self._idle_since = time.monotonic()
            return
        if self._idle_since is None:
            self._idle_since = time.monotonic()
            return
        if self.isVisible() and self._vis_dir != -1 and (time.monotonic() - self._idle_since) >= self._auto_hide_s:
            self.dissolve()

    def _build_tray_icon(self) -> QIcon:
        """Build a tightly-cropped, bright-rimmed multi-size liquid-chrome tray icon."""
        arr = self._shader.render_rgba(1.45, level=0.52, params=STATE_PRESETS["speaking"], t_wall=1.45)
        h, w, _ = arr.shape
        ys, xs = np.where(arr[..., 3] > 40)
        y0, y1 = max(0, int(ys.min()) - 2), min(h, int(ys.max()) + 3)
        x0, x1 = max(0, int(xs.min()) - 2), min(w, int(xs.max()) + 3)
        crop = arr[y0:y1, x0:x1].copy()
        ch, cw = crop.shape[:2]
        yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
        rr = np.sqrt(((xx - cw * 0.5) / (cw * 0.5)) ** 2 + ((yy - ch * 0.5) / (ch * 0.5)) ** 2)
        rim = np.exp(-(((rr - 0.90) / 0.10) ** 2.0)) * (crop[..., 3].astype(np.float32) / 255.0)
        rgb = crop[..., :3].astype(np.float32) / 255.0
        rgb = np.clip(
            rgb * 1.18 + rim[..., None] * np.array([0.42, 0.86, 1.0], dtype=np.float32) * 0.72,
            0.0,
            1.0,
        )
        crop[..., :3] = (rgb * 255.0).astype(np.uint8)
        qimg = QImage(crop.data, cw, ch, cw * 4, QImage.Format.Format_RGBA8888).copy()
        base_pix = QPixmap.fromImage(qimg)
        icon = QIcon()
        for sz in (16, 20, 24, 32, 48, 64):
            icon.addPixmap(
                base_pix.scaled(
                    sz, sz, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
        return icon

    def _setup_tray(self) -> None:
        import os

        if os.environ.get("AAKI_MANAGED_TRAY") == "1" or not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            self.setWindowIcon(self._build_tray_icon())
            return
        icon = self._build_tray_icon()
        self.setWindowIcon(icon)
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip("AAKI — say 'AAKI' or press Ctrl+Space")
        self._tray.activated.connect(self._on_tray_activated)
        menu = self._build_menu(for_tray=True)
        self._tray.setContextMenu(menu)
        self._tray.show()

    def _on_tray_activated(self, reason: Any) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.appear()
            self._idle_since = time.monotonic()

    def _apply_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, level))

    def _setup_sounds(self) -> None:
        self._sound_path = ROOT_DIR / "timer_complete.mp3"
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(0.9)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio_out)
        if self._sound_path.exists():
            self._player.setSource(QUrl.fromLocalFile(str(self._sound_path)))

        self._reminder_sound_path = ROOT_DIR / "reminder.mp3"
        self._reminder_audio_out = QAudioOutput(self)
        self._reminder_audio_out.setVolume(0.9)
        self._reminder_player = QMediaPlayer(self)
        self._reminder_player.setAudioOutput(self._reminder_audio_out)
        if self._reminder_sound_path.exists():
            self._reminder_player.setSource(QUrl.fromLocalFile(str(self._reminder_sound_path)))

    def _play_alert_sound(self) -> None:
        if self._sound_path.exists():
            self._player.setPosition(0)
            self._player.play()
        else:
            QApplication.beep()

    def _play_reminder_sound(self) -> None:
        if self._reminder_sound_path.exists():
            self._reminder_player.setPosition(0)
            self._reminder_player.play()
        else:
            self._play_alert_sound()

    def _on_timer_done(self, label: str) -> None:
        self.appear()
        self._timer_hold_until = time.monotonic() + 1.1
        self._idle_since = time.monotonic()
        is_reminder = label.startswith("Reminder:")
        if is_reminder:
            self._play_reminder_sound()
        else:
            self._play_alert_sound()
        self.setToolTip(f"AAKI — {label} done!")
        if self._tray is not None and is_reminder:
            self._tray.showMessage("AAKI Reminder", label[9:].strip(), QSystemTrayIcon.MessageIcon.Information, 6000)

    def _tick(self) -> None:
        now = time.monotonic()
        previewing = bool(self._preview_state) and now < self._preview_until
        fx_active = bool(self._fx_action) and (now - self._fx_start) < self._fx_dur
        if self._fx_action and not fx_active:
            self._fx_action = ""
        fast_mode = (
            self._vis_dir in (1, -1)
            or fx_active
            or (self._state == "listening" and self._smooth_level > 0.14)
            or (previewing and self._preview_state in ("appear", "disappear", "dissolve"))
        )
        target_ms = 20 if fast_mode else 33
        if self._anim.isActive() and self._anim.interval() != target_ms:
            self._anim.setInterval(target_ms)
        dt = 0.020 if fast_mode else 0.033
        self._t_wall += dt
        if self._wake_pulse > 0.0:
            self._wake_pulse = max(0.0, self._wake_pulse - dt / 0.55)
        if self._preview_state and not previewing:
            self._preview_state = ""
            if self._state == "idle":
                self._idle_since = now

        active_state = self._preview_state if (previewing and self._preview_state in STATE_PRESETS) else self._state
        target = STATE_PRESETS.get(active_state, STATE_PRESETS["idle"])
        lerp_rate = 0.34 if active_state == "error" else (0.26 if active_state == "thinking" else 0.14)
        self._params = lerp_params(self._params, target, lerp_rate)

        target_level = self._level
        if previewing and self._preview_state in ("speaking", "listening"):
            target_level = max(
                target_level,
                0.35 + 0.32 * (0.5 + 0.5 * math.sin(self._t_wall * 7.2)) * (0.6 + 0.4 * math.sin(self._t_wall * 2.1)),
            )
        is_listen = active_state == "listening"
        if target_level > self._smooth_level:
            rate = 0.82 if is_listen else 0.55
        else:
            rate = 0.26 if is_listen else 0.18
        self._smooth_level += (target_level - self._smooth_level) * rate

        flow = self._params.speed + 0.075 * self._smooth_level * (1.0 - self._params.muted_mix)
        self._t += flow

        vision_on = self._vision_active or (previewing and self._preview_state == "vision")
        v_target = 1.0 if vision_on else 0.0
        v_rate = 0.11 if vision_on else 0.13
        self._vision_mix += (v_target - self._vision_mix) * v_rate
        if abs(self._vision_mix - v_target) < 0.004:
            self._vision_mix = v_target

        dictation_on = self._dictation_active or (previewing and self._preview_state == "dictation")
        d_target = 1.0 if dictation_on else 0.0
        d_rate = 0.18 if dictation_on else 0.14
        self._dictation_mix += (d_target - self._dictation_mix) * d_rate
        if abs(self._dictation_mix - d_target) < 0.004:
            self._dictation_mix = d_target

        t_info = self._get_timer_remaining()
        preview_timer = previewing and self._preview_state == "timer"
        timer_on = t_info is not None or preview_timer or now < self._timer_hold_until
        if t_info is not None:
            self._last_timer_total = t_info[1]
            self.appear()
        elif preview_timer:
            self._last_timer_total = self._preview_dur
        tm_target = 1.0 if timer_on else 0.0
        tm_rate = 0.16 if timer_on else 0.12
        self._timer_mix += (tm_target - self._timer_mix) * tm_rate
        if abs(self._timer_mix - tm_target) < 0.004:
            self._timer_mix = tm_target

        # Fast 60 FPS multi-droplet ferrofluid show / hide curve
        if self._vis_dir == 1:
            self._vis_elapsed += dt
            dur = 0.78
            u = min(1.0, self._vis_elapsed / dur)
            self._vis = 1.0
            self.move(self._base_pos)
            self.setWindowOpacity(1.0)
            if u >= 1.0:
                self._vis = 1.0
                self._vis_dir = 0
                self._anim.setInterval(33)
                self.move(self._base_pos)
                self.setWindowOpacity(0.72 if self._ghost else self._idle_opacity)
        elif self._vis_dir == -1:
            self._vis_elapsed += dt
            dur = 0.80
            u = min(1.0, self._vis_elapsed / dur)
            self._vis = 1.0
            self.setWindowOpacity(1.0)
            if u >= 1.0:
                self._vis = 0.0
                self._vis_dir = 0
                self.hide()
                self._anim.setInterval(33)
                self._anim.stop()  # 0% UI CPU while hidden!
                return

        self.update()

    def paintEvent(self, event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Real-time HiDPI shader switcher (orb_shader untouched!)
        vm = self._vision_mix
        tm = self._timer_mix
        previewing_dissolve = (
            self._preview_state in ("appear", "disappear", "dissolve")
            and time.monotonic() < self._preview_until
        )
        if self._vis_dir in (1, -1) or previewing_dissolve:
            if previewing_dissolve:
                u = (time.monotonic() - self._preview_start) / max(1.0, self._preview_dur)
                cyc = (u * 3.0) % 1.0
                if self._preview_state == "appear":
                    # Vibrate -> SNAP whip-in -> POW liquid-tension recoil!
                    if cyc < 0.22:
                        prog, vb, pr = 0.90, cyc / 0.22, 0.0
                    elif cyc < 0.46:
                        q = (cyc - 0.22) / 0.24
                        prog, vb, pr = max(0.0, 0.90 * (1.0 - (q ** 2.8))), (1.0 - q) * 0.7, 0.0
                    else:
                        q = (cyc - 0.46) / 0.54
                        prog, vb, pr = 0.0, 0.0, math.exp(-q * 3.4) * (1.0 - q * 0.25)
                else:
                    # Vibrate -> SNAP rupture -> recoil glide & dissolve!
                    if cyc < 0.24:
                        prog, vb, pr = 0.0, cyc / 0.24, 0.0
                    elif cyc < 0.88:
                        q = (cyc - 0.24) / 0.64
                        prog = min(0.98, q)
                        vb = max(0.0, (1.0 - q * 3.5)) * 0.65
                        pr = math.exp(-q * 4.2)
                    else:
                        prog, vb, pr = 0.0, 0.0, 0.0
                frame = self._dissolve_shader.render_rgba(self._t_wall, progress=prog, vibe=vb, pow_recoil=pr)
            elif self._vis_dir == 1:
                # Appear (0.78s @ 60 FPS): taut hum -> whip-in SNAP -> silky liquid-tension slosh
                u = min(1.0, self._vis_elapsed / 0.78)
                if u < 0.22:
                    prog, vb, pr = 0.90, u / 0.22, 0.0
                elif u < 0.46:
                    q = (u - 0.22) / 0.24
                    prog, vb, pr = max(0.0, 0.90 * (1.0 - (q ** 2.8))), (1.0 - q) * 0.7, 0.0
                else:
                    q = (u - 0.46) / 0.54
                    prog, vb, pr = 0.0, 0.0, math.exp(-q * 3.4) * (1.0 - q * 0.25)
                f_meta = self._dissolve_shader.render_rgba(self._t_wall, progress=prog, vibe=vb, pow_recoil=pr)
                if u > 0.80:
                    mix = (u - 0.80) / 0.20
                    mix = mix * mix * (3.0 - 2.0 * mix)
                    f_orb = self._shader.render_rgba(
                        self._t, level=self._smooth_level, params=self._params, t_wall=self._t_wall
                    ).astype(np.float32)
                    frame = np.clip((1.0 - mix) * f_meta.astype(np.float32) + mix * f_orb, 0, 255).astype(np.uint8)
                else:
                    frame = f_meta
            else:
                # Disappear (0.80s @ 60 FPS): taut hum -> SNAP rupture -> 23-droplet silky vanish
                u = min(1.0, self._vis_elapsed / 0.80)
                if u < 0.22:
                    prog, vb, pr = 0.0, u / 0.22, 0.0
                else:
                    q = (u - 0.22) / 0.78
                    prog = min(1.0, q)
                    vb = max(0.0, (1.0 - q * 3.8)) * 0.55
                    pr = math.exp(-q * 4.4)
                f_meta = self._dissolve_shader.render_rgba(self._t_wall, progress=prog, vibe=vb, pow_recoil=pr)
                if u < 0.12:
                    mix = u / 0.12
                    mix = mix * mix * (3.0 - 2.0 * mix)
                    f_orb = self._shader.render_rgba(
                        self._t, level=self._smooth_level, params=self._params, t_wall=self._t_wall
                    ).astype(np.float32)
                    frame = np.clip((1.0 - mix) * f_orb + mix * f_meta.astype(np.float32), 0, 255).astype(np.uint8)
                else:
                    frame = f_meta
        elif tm > 0.005:
            t_info = self._get_timer_remaining()
            if t_info:
                rem_s, tot_s = t_info
                paused, ev_kind, ev_at = self._get_timer_meta()
            elif self._preview_state == "timer" and time.monotonic() < self._preview_until:
                rem_s = max(0.0, self._preview_until - time.monotonic())
                tot_s = self._preview_dur
                paused, ev_kind, ev_at = False, "", 0.0
            else:
                rem_s, tot_s = 0.0, self._last_timer_total
                paused, ev_kind, ev_at = self._get_timer_meta()
            age = time.monotonic() - ev_at if ev_at > 0.0 else 99.0
            impulse = 0.0
            flash_amt = 0.0
            if 0.0 <= age < 0.75:
                # Damped elastic spring recoil + flash on +time / -time / resume
                decay = (1.0 - age / 0.75) ** 2.0
                if ev_kind == "add":
                    impulse = math.cos(age * 16.0) * decay * 1.15
                    flash_amt = decay
                elif ev_kind == "sub":
                    impulse = -math.cos(age * 18.0) * decay * 0.92
                    flash_amt = decay
                elif ev_kind == "resume":
                    impulse = math.cos(age * 14.0) * decay * 0.65
                    flash_amt = decay * 0.75
            # Gentle physical tick bounce on every second flip (unless paused)
            tick_bounce = 0.0
            if not paused and rem_s > 0.0:
                sub_t = math.ceil(rem_s) - rem_s
                if sub_t < 0.25:
                    tick_bounce = math.exp(-sub_t * 14.0) * 0.42
            self._timer_impulse = impulse + tick_bounce + self._smooth_level * 0.22
            f_timer = self._timer_shader.render_rgba(
                remaining_s=rem_s,
                total_s=tot_s,
                t_wall=self._t_wall,
                level=self._smooth_level,
                paused=paused,
                impulse=impulse,
                flash_kind=ev_kind,
                flash_amt=flash_amt,
            )
            if tm >= 0.995:
                frame = f_timer
            else:
                f_base = self._shader.render_rgba(
                    self._t, level=self._smooth_level, params=self._params, t_wall=self._t_wall
                ).astype(np.float32)
                blend = tm * tm * (3.0 - 2.0 * tm)
                frame = np.clip((1.0 - blend) * f_base + blend * f_timer.astype(np.float32), 0, 255).astype(np.uint8)
        elif vm <= 0.005:
            frame = self._shader.render_rgba(
                self._t,
                level=self._smooth_level,
                params=self._params,
                t_wall=self._t_wall,
            )
        elif vm >= 0.995:
            frame = self._vision_shader.render_rgba(
                self._t,
                level=self._smooth_level,
                open_progress=1.0,
            )
        else:
            f_orb = self._shader.render_rgba(
                self._t,
                level=self._smooth_level,
                params=self._params,
                t_wall=self._t_wall,
            ).astype(np.float32)
            f_vis = self._vision_shader.render_rgba(
                self._t,
                level=self._smooth_level,
                open_progress=vm,
            ).astype(np.float32)
            blend = vm * vm * (3.0 - 2.0 * vm)
            frame = np.clip((1.0 - blend) * f_orb + blend * f_vis, 0, 255).astype(np.uint8)
        # Apply Design 1 kinetic surface choreography pulse if active (zero cost when idle)
        fx_sx, fx_sy, fx_dx, fx_dy = 1.0, 1.0, 0.0, 0.0
        if self._fx_action:
            fx_u = (time.monotonic() - self._fx_start) / max(0.05, self._fx_dur)
            if 0.0 < fx_u < 1.0:
                frame = self._action_fx.apply(frame, self._fx_action, fx_u)
                fx_sx, fx_sy, fx_dx, fx_dy = self._action_fx.transform_for(self._fx_action, fx_u)

        dm = self._dictation_mix
        if dm > 0.005:
            is_thinking = self._state == "thinking" or (
                self._preview_state == "dictation"
                and time.monotonic() < self._preview_until
                and ((time.monotonic() - self._preview_start) % 6.0) >= 3.2
            )
            d_qimg = self._dictation_shader.render_qimage(
                self._t,
                self._t_wall,
                level=self._smooth_level,
                thinking=is_thinking,
            )
            d_ptr = d_qimg.constBits()
            d_bgra = np.frombuffer(d_ptr, dtype=np.uint8).reshape((d_qimg.height(), d_qimg.width(), 4))
            # Convert Premultiplied BGRA -> RGBA float blend cleanly onto orb frame
            d_rgba = d_bgra[:, :, [2, 1, 0, 3]].copy()
            if dm >= 0.995:
                frame = d_rgba
            else:
                blend = dm * dm * (3.0 - 2.0 * dm)
                frame = np.clip((1.0 - blend) * frame.astype(np.float32) + blend * d_rgba.astype(np.float32), 0, 255).astype(np.uint8)

        h, w, _ = frame.shape
        qimg = QImage(frame.data, w, h, w * 4, QImage.Format.Format_RGBA8888)
        # Scale the 140px internal render grid to the EXACT full logical orb canvas size
        # so the orb stays full-size and pixel-aligned with the wake pulse ring at any DPI!
        qimg.setDevicePixelRatio(w / float(self._canvas))

        # Allow elastic snap/coil scale bounce during dramatic appear/disappear (+ live timer recoil + action FX)
        s = max(0.18, self._vis) * (1.0 + self._timer_impulse * 0.11)
        sx = s * fx_sx
        sy = s * fx_sy
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        if abs(sx - 1.0) > 0.004 or abs(sy - 1.0) > 0.004 or abs(fx_dx) > 0.002 or abs(fx_dy) > 0.002:
            p.save()
            p.translate(cx + fx_dx * self.width(), cy + fx_dy * self.height())
            p.scale(sx, sy)
            p.translate(-cx, -cy)
            p.drawImage(0, 0, qimg)
            p.restore()
        else:
            p.drawImage(0, 0, qimg)

        # First-second wake acknowledge pulse (instant feedback before cloud connects)
        if self._wake_pulse > 0.01:
            u = 1.0 - self._wake_pulse
            eased = 1.0 - (1.0 - u) ** 2.4
            rad = (self._canvas * 0.30) + eased * (self._canvas * 0.19)
            alpha = int(round(max(0.0, (1.0 - u) ** 1.35) * 195))
            pen = QPen(QColor(150, 228, 255, alpha), max(1.2, 2.6 * (1.0 - u * 0.6)))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2.0, rad * 2.0))

        p.end()

    def enterEvent(self, event: Any) -> None:
        self._hovering = True
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovering = False
        if self._state == "idle":
            self._idle_since = time.monotonic()
        super().leaveEvent(event)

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
                snapped = self._clamp_and_snap(self.x(), self.y(), snap=True)
                self.move(snapped)
                self._base_pos = QPoint(snapped.x(), snapped.y())
                self._save_position()
            else:
                self._on_toggle()
            self._drag_offset = None
            self._press_pos = None

    def _build_menu(self, for_tray: bool = False) -> QMenu:
        import os

        menu = QMenu(self)

        if for_tray:
            a_show = QAction("Show Orb", menu)
            a_show.triggered.connect(lambda: (self.appear(), setattr(self, "_idle_since", time.monotonic())))
            menu.addAction(a_show)

        hk = self._cfg.get("hotkeys", {}) or {}
        toggle_hk = str(hk.get("toggle_voice", "ctrl+space")).title()
        screen_hk = str(hk.get("voice_with_screen", "ctrl+shift+space")).title()

        a_toggle = QAction(f"Toggle Voice  ({toggle_hk})", menu)
        a_toggle.triggered.connect(self._on_hotkey_toggle)
        menu.addAction(a_toggle)

        a_screen = QAction(f"Voice + Screen  ({screen_hk})", menu)
        a_screen.triggered.connect(self._on_hotkey_screen)
        menu.addAction(a_screen)

        dictate_hk = str(hk.get("dictate", "ctrl+alt+space")).title()
        a_dictate = QAction(f"Dictate to Text Box  ({dictate_hk})", menu)
        a_dictate.triggered.connect(self._on_hotkey_dictate)
        menu.addAction(a_dictate)

        a_mute = QAction("Mute / Unmute Mic", menu)
        a_mute.triggered.connect(lambda: self._on_mute())
        menu.addAction(a_mute)

        a_ghost = QAction("Ghost Mode (Click-Through)", menu)
        a_ghost.setCheckable(True)
        a_ghost.setChecked(self._ghost)
        a_ghost.triggered.connect(lambda checked: self.set_ghost_mode(bool(checked)))
        menu.addAction(a_ghost)

        a_pin = QAction("Pin on Screen (Stay Visible)", menu)
        a_pin.setCheckable(True)
        a_pin.setChecked(self._pinned)
        a_pin.triggered.connect(lambda checked: self.set_pinned(checked))
        menu.addAction(a_pin)

        a_vis = QAction("Vision Mode (Watch Screen)", menu)
        a_vis.setCheckable(True)
        a_vis.setChecked(self._vision_active)
        a_vis.triggered.connect(lambda checked: self._on_toggle_vision(checked))
        menu.addAction(a_vis)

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
        return menu

    def _show_menu(self, global_pos: QPoint) -> None:
        self._menu_open = True
        try:
            self._build_menu(for_tray=False).exec(global_pos)
        finally:
            self._menu_open = False
            if self._state == "idle":
                self._idle_since = time.monotonic()
