"""Single entry point for AAKI."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time

from PySide6.QtWidgets import QApplication

from aaki.audio_duck import AudioDucker
from aaki.clipboard_history import ClipboardHistory
from aaki.config import ROOT_DIR, load_config
from aaki.dictation import DictationEngine
from aaki.form_bridge import start_bridge_server
from aaki.hotkeys import GlobalHotkeyListener
from aaki.orb import OrbWidget
from aaki.reminders import ReminderManager
from aaki.toast import show_reminder_toast
from aaki.tools import TimerManager
from aaki.voice_live import GeminiLiveEngine
from aaki.wakeword import WakeWordListener


def _setup_logging() -> None:
    log_path = ROOT_DIR / "aaki.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8")],
    )


_MUTEX_NAME = "Local\\AAKI_SingleInstance_Mutex"
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance() -> int | None:
    """Return a Win32 mutex handle if we are the only AAKI instance, else None."""
    if sys.platform != "win32":
        return 1
    kernel32 = ctypes.windll.kernel32
    kernel32.SetLastError(0)
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        return 1
    if kernel32.GetLastError() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def main() -> int:
    _setup_logging()
    mutex_handle = _acquire_single_instance()
    if mutex_handle is None:
        logging.getLogger("aaki.main").info("AAKI is already running; exiting duplicate instance.")
        return 0
    cfg = load_config()
    app = QApplication(sys.argv)
    app.setApplicationName("AAKI")
    app.setQuitOnLastWindowClosed(False)

    orb_ref: list[OrbWidget] = []

    def on_timer_done(label: str) -> None:
        if orb_ref:
            orb_ref[0].timer_finished.emit(label)

    timers = TimerManager(on_done=on_timer_done)
    def on_reminder_due(text: str) -> None:
        on_timer_done(f"Reminder: {text}")
        show_reminder_toast(
            text,
            on_snooze=lambda q: reminders.snooze(query=q, minutes=10),
            on_done=lambda q: reminders.complete(q),
        )

    reminders = ReminderManager(on_due=on_reminder_due)
    reminders.start()

    def on_state(state: str, note: str) -> None:
        if orb_ref:
            orb_ref[0].state_changed.emit(state, note)

    def on_level(level: float) -> None:
        if orb_ref:
            orb_ref[0].level_changed.emit(level)

    def on_pin_change(pinned: bool) -> None:
        if orb_ref:
            orb_ref[0].pin_changed.emit(pinned)

    def on_ghost_change(enabled: bool) -> None:
        if orb_ref:
            orb_ref[0].ghost_changed.emit(enabled)

    def on_hide_now() -> None:
        if orb_ref:
            orb_ref[0].hide_requested.emit()

    def on_vision_change(active: bool) -> None:
        if orb_ref:
            orb_ref[0].vision_changed.emit(active)

    def on_preview_state(state: str, seconds: float) -> None:
        if orb_ref:
            orb_ref[0].preview_requested.emit(state, seconds)

    def on_action_fx(action: str) -> None:
        if orb_ref:
            orb_ref[0].action_triggered.emit(action)

    def on_start_dictation_from_voice(press_enter: bool = False) -> None:
        # Wait until AAKI's spoken cue ("Go ahead." / "Got it.") completely finishes
        # playing + a 0.30s reverb tail so dictation never types AAKI's own words!
        def _switch() -> None:
            deadline = time.monotonic() + 2.8
            time.sleep(0.35)
            while engine.is_playing_audio() and time.monotonic() < deadline:
                time.sleep(0.06)
            time.sleep(0.30)
            dictation.start(return_to_live=True, press_enter=press_enter)

        threading.Thread(target=_switch, daemon=True, name="aaki-dictate-handoff").start()

    audio_cfg = cfg.get("audio", {}) or {}
    ducker = AudioDucker(
        enabled=bool(audio_cfg.get("duck_other_apps", True)),
        duck_level=float(audio_cfg.get("duck_level", 0.22)),
    )
    clip_history = ClipboardHistory()
    clip_history.start()

    start_bridge_server()
    from aaki.screen_text import warmup_uia
    threading.Thread(target=warmup_uia, daemon=True, name="aaki-uia-warm").start()

    engine = GeminiLiveEngine(
        on_state=on_state,
        on_level=on_level,
        timers=timers,
        reminders=reminders,
        on_pin_change=on_pin_change,
        on_ghost_change=on_ghost_change,
        on_hide_now=on_hide_now,
        on_vision_change=on_vision_change,
        on_preview_state=on_preview_state,
        on_start_dictation=on_start_dictation_from_voice,
        on_action_fx=on_action_fx,
        ducker=ducker,
        clip_history=clip_history,
    )

    hk_cfg = cfg.get("hotkeys", {}) or {}
    toggle_key = str(hk_cfg.get("toggle_voice", "ctrl+space"))
    screen_key = str(hk_cfg.get("voice_with_screen", "ctrl+shift+space"))
    dictate_key = str(hk_cfg.get("dictate", "ctrl+alt+space"))

    def on_dictation_chime() -> None:
        wake.ignore_speaker_for(1.0)
        if orb_ref:
            orb_ref[0].chime_requested.emit()

    dictation = DictationEngine(
        on_state=on_state,
        on_level=on_level,
        on_done_chime=on_dictation_chime,
        stop_live_if_active=lambda: engine.stop_session() if engine.active else None,
        on_return_to_live=lambda: engine.start_session(send_screen=False) if not engine.active else None,
        on_action_fx=on_action_fx,
        on_mode_change=lambda active: orb_ref[0].dictation_changed.emit(active) if orb_ref else None,
        on_hide_after_paste=on_hide_now,
        ducker=ducker,
    )

    def quit_app() -> None:
        reminders.stop()
        dictation.stop()
        wake.stop()
        hotkeys.stop()
        clip_history.stop()
        engine.stop_session()
        ducker.restore_all()
        app.quit()

    def on_wake_trigger() -> None:
        if not engine.active and not dictation.active:
            engine.start_session(send_screen=False)

    wake_enabled = bool(cfg.get("wake_word_enabled", True))
    aliases = list(cfg.get("wake_word_aliases") or [cfg.get("wake_word", "aaki")])

    def on_offline_command(cmd: str) -> None:
        if cmd == "volume_up":
            engine._tools.execute("set_volume", {"action": "up"})
            on_action_fx("volume_up")
        elif cmd == "volume_down":
            engine._tools.execute("set_volume", {"action": "down"})
            on_action_fx("volume_down")
        elif cmd == "mute":
            engine._tools.execute("set_volume", {"action": "mute"})
            on_action_fx("mute")
        elif cmd == "media_toggle":
            engine._tools.execute("media_control", {"action": "toggle"})
            on_action_fx("play")
        elif cmd == "media_next":
            engine._tools.execute("media_control", {"action": "next"})
            on_action_fx("next")
        elif cmd == "media_prev":
            engine._tools.execute("media_control", {"action": "previous"})
            on_action_fx("previous")
        elif cmd == "hide":
            on_hide_now()
        elif cmd == "dictate":
            dictation.start(return_to_live=False)

    wake = WakeWordListener(
        aliases=aliases,
        on_wake=lambda: orb_ref[0].wake_detected.emit() if orb_ref else None,
        is_paused=lambda: engine.active or dictation.active,
        sample_rate=int(audio_cfg.get("input_sample_rate", 16000)),
        ignore_speaker_audio=bool(audio_cfg.get("ignore_speaker_audio", True)),
        on_offline_command=on_offline_command,
        onnx_enabled=bool(cfg.get("wake_word_onnx", False)),
        wake_engine=str(cfg.get("wake_word_engine", "sherpa")),
    )

    def toggle_wake() -> bool:
        new_val = not wake.enabled
        wake.set_enabled(new_val)
        return new_val

    def on_orb_click() -> None:
        if dictation.active:
            dictation.stop()
            return
        if engine.vision_mode:
            engine.set_vision_mode(False)
            return
        engine.toggle_session(send_screen=False)

    orb = OrbWidget(
        cfg=cfg,
        on_toggle=on_orb_click,
        on_screen=lambda: engine.toggle_session(send_screen=True),
        on_dictate=dictation.toggle,
        on_mute=engine.toggle_mute,
        on_wake=on_wake_trigger,
        on_toggle_wake=toggle_wake,
        is_wake_enabled=lambda: wake.enabled,
        on_toggle_vision=engine.set_vision_mode,
        on_force_sleep=engine.stop_session,
        get_timer_progress=timers.progress,
        get_timer_remaining=timers.remaining,
        get_timer_meta=lambda: (timers.is_paused(), *timers.last_event()),
        on_quit=quit_app,
    )
    orb_ref.append(orb)

    if wake_enabled:
        wake.start()
    else:
        wake.set_enabled(False)

    hotkeys = GlobalHotkeyListener(
        [
            (toggle_key, orb.hotkey_toggle.emit),
            (screen_key, orb.hotkey_screen.emit),
            (dictate_key, orb.hotkey_dictate.emit),
        ]
    )
    hotkeys.start()

    orb.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
