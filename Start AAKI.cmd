@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  echo [X] AAKI virtual environment not found. Run: uv sync
  pause
  exit /b 1
)

start "" ".venv\Scripts\pythonw.exe" -m aaki.main
exit /b 0
