"""Interactive native Windows 11 Action Center toast notifications for AAKI reminders.

Shows real clickable `Snooze 10m` and `Done` buttons even when AAKI runs under
`tray_launcher` (where `OrbWidget._tray` is None). Falls back silently if WinRT
toasts are unavailable.
"""

from __future__ import annotations

import logging
import sys
from typing import Callable

from aaki.config import ROOT_DIR

log = logging.getLogger("aaki.toast")

_LOGO_PATH = ROOT_DIR / "aaki" / "aaki_logo.ico"
_toaster = None


def _get_toaster():
    global _toaster
    if _toaster is not None:
        return _toaster
    if sys.platform != "win32":
        return None
    try:
        from windows_toasts import InteractableWindowsToaster

        _toaster = InteractableWindowsToaster("AAKI")
    except Exception as exc:
        log.warning("WindowsToaster unavailable: %s", exc)
        _toaster = False
    return _toaster or None


def show_reminder_toast(
    text: str,
    on_snooze: Callable[[str], None] | None = None,
    on_done: Callable[[str], None] | None = None,
) -> bool:
    """Display an interactive Windows toast with Snooze 10m & Done buttons."""
    toaster = _get_toaster()
    if toaster is None:
        return False
    try:
        from windows_toasts import Toast, ToastAudio, ToastButton, ToastDisplayImage

        toast = Toast()
        toast.text_fields = ["AAKI Reminder", text.strip()]
        toast.audio = ToastAudio(silent=True)  # reminder.mp3 plays cleanly via QMediaPlayer
        if _LOGO_PATH.exists():
            try:
                toast.AddImage(ToastDisplayImage.fromPath(str(_LOGO_PATH)))
            except Exception:
                pass
        toast.AddAction(ToastButton("Snooze 10m", "snooze"))
        toast.AddAction(ToastButton("Done", "done"))

        def _handle_activated(event_args) -> None:
            arg = str(getattr(event_args, "arguments", "") or "").strip().lower()
            if arg == "snooze" and on_snooze:
                log.info("Reminder toast Snooze 10m clicked: %r", text)
                on_snooze(text)
            elif arg == "done" and on_done:
                log.info("Reminder toast Done clicked: %r", text)
                on_done(text)

        toast.on_activated = _handle_activated
        toaster.show_toast(toast)
        return True
    except Exception as exc:
        log.warning("Failed to show interactive reminder toast: %s", exc)
        return False
