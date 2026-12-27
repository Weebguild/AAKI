"""Persistent local reminders stored in reminders.json with a lightweight background checker."""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable

from aaki.config import ROOT_DIR

REMINDERS_PATH = ROOT_DIR / "reminders.json"


def _load() -> list[dict[str, Any]]:
    if not REMINDERS_PATH.exists():
        return []
    try:
        data = json.loads(REMINDERS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items: list[dict[str, Any]]) -> None:
    REMINDERS_PATH.write_text(
        json.dumps(items, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


class ReminderManager:
    """Tracks persistent reminders across restarts and triggers callbacks when due."""

    def __init__(self, on_due: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._on_due = on_due
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="aaki-reminders")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def add(self, text: str, due_iso: str) -> dict[str, Any]:
        due_dt = datetime.fromisoformat(due_iso.replace("Z", "+00:00"))
        if due_dt.tzinfo is not None:
            due_dt = due_dt.astimezone().replace(tzinfo=None)
        item = {
            "id": uuid.uuid4().hex[:6],
            "text": text.strip(),
            "due": due_dt.isoformat(timespec="minutes"),
        }
        with self._lock:
            items = _load()
            items.append(item)
            items.sort(key=lambda x: x.get("due", ""))
            _save(items)
        return item

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return _load()

    def delete(self, query: str) -> int:
        q = query.strip().lower()
        with self._lock:
            items = _load()
            kept = [
                x
                for x in items
                if q != str(x.get("id", "")).lower() and q not in str(x.get("text", "")).lower()
            ]
            removed = len(items) - len(kept)
            if removed:
                _save(kept)
            return removed

    def _loop(self) -> None:
        while not self._stop.wait(10.0):
            now_str = datetime.now().isoformat(timespec="minutes")
            due_items: list[dict[str, Any]] = []
            with self._lock:
                items = _load()
                if not items:
                    continue
                remaining = []
                for item in items:
                    if str(item.get("due", "")) <= now_str:
                        due_items.append(item)
                    else:
                        remaining.append(item)
                if due_items:
                    _save(remaining)
            for item in due_items:
                if self._on_due:
                    self._on_due(str(item.get("text", "Reminder")))
