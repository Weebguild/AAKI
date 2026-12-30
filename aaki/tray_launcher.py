"""Permanent ultra-lightweight Windows system tray launcher for AAKI.

Holds zero mic, audio, Vosk, or Gemini resources. Stays in the tray even when
AAKI is switched off so you can start, stop, or restart AAKI anytime in one click.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

ROOT_DIR = Path(__file__).resolve().parent.parent
LOGO_PATH = ROOT_DIR / "aaki" / "aaki_logo.ico"
PYTHONW = ROOT_DIR / ".venv" / "Scripts" / "pythonw.exe"
MUTEX_NAME = "Local\\AAKI_TrayLauncher_Mutex"
APP_MUTEX_NAME = "Local\\AAKI_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183


def _acquire_mutex(name: str) -> int | None:
    if sys.platform != "win32":
        return 1
    k32 = ctypes.windll.kernel32
    k32.SetLastError(0)
    h = k32.CreateMutexW(None, False, name)
    if not h:
        return 1
    if k32.GetLastError() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(h)
        return None
    return int(h)


def _is_aaki_running() -> bool:
    """Fast check via AAKI's Win32 single-instance mutex (zero subprocess overhead)."""
    if sys.platform != "win32":
        return False
    k32 = ctypes.windll.kernel32
    h = k32.OpenMutexW(0x00100000, False, APP_MUTEX_NAME)  # SYNCHRONIZE
    if h:
        k32.CloseHandle(h)
        return True
    return False


def _start_aaki() -> None:
    if _is_aaki_running():
        return
    exe = str(PYTHONW if PYTHONW.exists() else Path(sys.executable))
    env = os.environ.copy()
    env["AAKI_MANAGED_TRAY"] = "1"
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [exe, "-m", "aaki.main"],
        cwd=str(ROOT_DIR),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )


def _stop_aaki() -> None:
    if sys.platform != "win32":
        return
    cmd = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*aaki.main*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=8,
    )


def main() -> int:
    _mutex = _acquire_mutex(MUTEX_NAME)
    if _mutex is None:
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("AAKI Launcher")
    app.setQuitOnLastWindowClosed(False)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        _start_aaki()
        return 0

    icon = QIcon(str(LOGO_PATH)) if LOGO_PATH.exists() else QIcon()
    tray = QSystemTrayIcon(icon)
    tray.setToolTip("AAKI Launcher")

    menu = QMenu()
    a_status = QAction("AAKI: Checking…", menu)
    a_status.setEnabled(False)
    menu.addAction(a_status)
    menu.addSeparator()

    a_toggle = QAction("Start AAKI", menu)
    a_restart = QAction("Restart AAKI", menu)
    a_folder = QAction("Open AAKI Folder", menu)
    menu.addAction(a_toggle)
    menu.addAction(a_restart)
    menu.addAction(a_folder)
    menu.addSeparator()

    a_exit = QAction("Exit Launcher", menu)
    menu.addAction(a_exit)

    def refresh() -> None:
        running = _is_aaki_running()
        if running:
            a_status.setText("AAKI: ON")
            a_toggle.setText("Turn Off AAKI")
            tray.setToolTip("AAKI is ON — click to turn off")
        else:
            a_status.setText("AAKI: OFF")
            a_toggle.setText("Turn On AAKI")
            tray.setToolTip("AAKI is OFF — click to turn on")

    def toggle_aaki() -> None:
        if _is_aaki_running():
            _stop_aaki()
        else:
            _start_aaki()
        QTimer.singleShot(800, refresh)

    def restart_aaki() -> None:
        _stop_aaki()
        QTimer.singleShot(600, lambda: (_start_aaki(), QTimer.singleShot(900, refresh)))

    def on_activated(reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            toggle_aaki()

    a_toggle.triggered.connect(toggle_aaki)
    a_restart.triggered.connect(restart_aaki)
    a_folder.triggered.connect(lambda: os.startfile(str(ROOT_DIR)))
    a_exit.triggered.connect(app.quit)
    tray.activated.connect(on_activated)
    tray.setContextMenu(menu)
    tray.show()

    # Auto-start AAKI on first launch if requested via --no-autostart absent
    if "--no-autostart" not in sys.argv:
        _start_aaki()

    timer = QTimer()
    timer.timeout.connect(refresh)
    timer.start(2000)
    QTimer.singleShot(700, refresh)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
