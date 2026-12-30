"""Persistent local reminders stored in reminders.json with recurrence, snooze, priority & history."""

from __future__ import annotations

import calendar
import json
import re
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable

from aaki.config import ROOT_DIR

REMINDERS_PATH = ROOT_DIR / "reminders.json"
_MAX_DONE_HISTORY = 20
_PRIO_RANK = {"high": 0, "normal": 1, "low": 2}


def _load() -> list[dict[str, Any]]:
    if not REMINDERS_PATH.exists():
        return []
    try:
        data = json.loads(REMINDERS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items: list[dict[str, Any]]) -> None:
    tmp = REMINDERS_PATH.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(items, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(REMINDERS_PATH)


def _parse_due(due_iso: str) -> datetime:
    due_dt = datetime.fromisoformat(due_iso.strip().replace("Z", "+00:00"))
    if due_dt.tzinfo is not None:
        due_dt = due_dt.astimezone().replace(tzinfo=None)
    return due_dt.replace(second=0, microsecond=0)


def _normalize_repeat(repeat: str) -> str:
    r = (repeat or "").strip().lower()
    if r in ("", "none", "once", "no"):
        return ""
    if r in ("daily", "day", "everyday", "every day"):
        return "daily"
    if r in ("weekdays", "weekday", "every weekday", "workdays"):
        return "weekdays"
    if r in ("weekends", "weekend", "every weekend"):
        return "weekends"
    if r in ("weekly", "week", "every week"):
        return "weekly"
    if r in ("monthly", "month", "every month"):
        return "monthly"
    if r in ("hourly", "hour", "every hour"):
        return "hourly"
    # Custom intervals: "every 2h", "every 30m", "every 3d", "2h", "30m", "3d"
    m = re.fullmatch(r"(?:every\s+)?(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)", r)
    if m:
        n = max(1, int(m.group(1)))
        unit = m.group(2)[0]
        return f"every {n}{unit}"
    return ""


def _next_occurrence(due_dt: datetime, repeat: str, now_dt: datetime) -> datetime:
    """Advance a recurring reminder past `now_dt` so sleeping laptops never storm-fire."""
    rep = _normalize_repeat(repeat)
    nxt = due_dt
    guard = 0
    while nxt <= now_dt and guard < 2000:
        guard += 1
        if rep == "hourly":
            nxt += timedelta(hours=1)
        elif rep == "daily":
            nxt += timedelta(days=1)
        elif rep == "weekdays":
            nxt += timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt += timedelta(days=1)
        elif rep == "weekends":
            nxt += timedelta(days=1)
            while nxt.weekday() < 5:
                nxt += timedelta(days=1)
        elif rep == "weekly":
            nxt += timedelta(weeks=1)
        elif rep == "monthly":
            year = nxt.year + (nxt.month // 12)
            month = (nxt.month % 12) + 1
            day = min(nxt.day, calendar.monthrange(year, month)[1])
            nxt = nxt.replace(year=year, month=month, day=day)
        elif rep.startswith("every "):
            n = int(rep[6:-1])
            unit = rep[-1]
            if unit == "m":
                nxt += timedelta(minutes=n)
            elif unit == "h":
                nxt += timedelta(hours=n)
            else:
                nxt += timedelta(days=n)
        else:
            break
    return nxt


def _normalize_priority(priority: str) -> str:
    p = (priority or "").strip().lower()
    if p in ("high", "urgent", "important"):
        return "high"
    if p in ("low", "minor"):
        return "low"
    return "normal"


def _humanize_due(due_iso: str, now_dt: datetime | None = None) -> str:
    try:
        dt = _parse_due(due_iso)
    except Exception:
        return due_iso
    now = now_dt or datetime.now()
    t_str = dt.strftime("%I:%M %p").lstrip("0")
    day_diff = (dt.date() - now.date()).days
    if day_diff == 0:
        return f"Today at {t_str}"
    if day_diff == 1:
        return f"Tomorrow at {t_str}"
    if day_diff == -1:
        return f"Yesterday at {t_str}"
    if 1 < day_diff < 7:
        return f"{dt.strftime('%a')} at {t_str}"
    return f"{dt.strftime('%b %d')} at {t_str}"


def _format_item(item: dict[str, Any], now_dt: datetime | None = None) -> dict[str, Any]:
    out = dict(item)
    out.setdefault("repeat", "")
    out.setdefault("priority", "normal")
    out.setdefault("done", False)
    if out.get("due"):
        out["due_human"] = _humanize_due(str(out["due"]), now_dt)
    return out


def _trim_done(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active = [x for x in items if not x.get("done")]
    done = [x for x in items if x.get("done")]
    done.sort(key=lambda x: str(x.get("completed_at", x.get("due", ""))), reverse=True)
    return active + done[:_MAX_DONE_HISTORY]


def _matches_query(item: dict[str, Any], query: str) -> bool:
    q = query.strip().lower()
    if not q:
        return False
    return q == str(item.get("id", "")).lower() or q in str(item.get("text", "")).lower()


class ReminderManager:
    """Tracks persistent reminders across restarts and triggers callbacks when due."""

    def __init__(self, on_due: Callable[[str], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._on_due = on_due
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_fired: dict[str, Any] | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="aaki-reminders")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def add(
        self,
        text: str,
        due_iso: str,
        repeat: str = "",
        priority: str = "normal",
    ) -> dict[str, Any]:
        due_dt = _parse_due(due_iso)
        item = {
            "id": uuid.uuid4().hex[:6],
            "text": text.strip(),
            "due": due_dt.isoformat(timespec="minutes"),
            "repeat": _normalize_repeat(repeat),
            "priority": _normalize_priority(priority),
            "done": False,
        }
        with self._lock:
            items = _load()
            items.append(item)
            items.sort(key=lambda x: (bool(x.get("done")), str(x.get("due", "")), _PRIO_RANK.get(str(x.get("priority", "normal")), 1)))
            _save(_trim_done(items))
        return _format_item(item)

    def list_all(self, query: str = "") -> list[dict[str, Any]]:
        now = datetime.now()
        q = (query or "").strip().lower()
        with self._lock:
            items = _load()

        if q == "done":
            res = [x for x in items if x.get("done")]
        elif q == "all":
            res = items
        else:
            res = [x for x in items if not x.get("done")]
            if q == "today":
                res = [x for x in res if str(x.get("due", "")).startswith(now.strftime("%Y-%m-%d"))]
            elif q == "tomorrow":
                tmr = (now + timedelta(days=1)).strftime("%Y-%m-%d")
                res = [x for x in res if str(x.get("due", "")).startswith(tmr)]
            elif q in ("high", "urgent", "important"):
                res = [x for x in res if str(x.get("priority", "normal")).lower() == "high"]
            elif q in ("recurring", "repeat", "repeating"):
                res = [x for x in res if bool(x.get("repeat"))]
            elif q and q not in ("upcoming", "active"):
                res = [x for x in res if _matches_query(x, q)]

        res.sort(key=lambda x: (bool(x.get("done")), str(x.get("due", "")), _PRIO_RANK.get(str(x.get("priority", "normal")), 1)))
        return [_format_item(x, now) for x in res]

    def update(
        self,
        query: str,
        text: str = "",
        due_iso: str = "",
        repeat: str | None = None,
        priority: str = "",
    ) -> dict[str, Any] | None:
        with self._lock:
            items = _load()
            target = next((x for x in items if not x.get("done") and _matches_query(x, query)), None)
            if target is None:
                return None
            if text.strip():
                target["text"] = text.strip()
            if due_iso.strip():
                target["due"] = _parse_due(due_iso).isoformat(timespec="minutes")
            if repeat is not None and repeat.strip():
                target["repeat"] = _normalize_repeat(repeat)
            if priority.strip():
                target["priority"] = _normalize_priority(priority)
            items.sort(key=lambda x: (bool(x.get("done")), str(x.get("due", "")), _PRIO_RANK.get(str(x.get("priority", "normal")), 1)))
            _save(items)
            return _format_item(target)

    def snooze(self, query: str = "", minutes: int = 10) -> dict[str, Any] | None:
        mins = max(1, min(1440, int(minutes or 10)))
        new_due = (datetime.now() + timedelta(minutes=mins)).replace(second=0, microsecond=0)
        with self._lock:
            items = _load()
            target: dict[str, Any] | None = None
            if query.strip():
                target = next((x for x in items if _matches_query(x, query)), None)
            if target is None and self._last_fired is not None:
                last_id = str(self._last_fired.get("id", ""))
                target = next((x for x in items if str(x.get("id", "")) == last_id), None)
                if target is None:
                    # Recreate snoozed one-shot from last fired reminder
                    target = dict(self._last_fired)
                    target["id"] = uuid.uuid4().hex[:6]
                    target["done"] = False
                    items.append(target)
            if target is None:
                return None
            target["due"] = new_due.isoformat(timespec="minutes")
            target["done"] = False
            target.pop("completed_at", None)
            items.sort(key=lambda x: (bool(x.get("done")), str(x.get("due", "")), _PRIO_RANK.get(str(x.get("priority", "normal")), 1)))
            _save(_trim_done(items))
            return _format_item(target)

    def complete(self, query: str) -> dict[str, Any] | None:
        now = datetime.now()
        with self._lock:
            items = _load()
            target = next((x for x in items if not x.get("done") and _matches_query(x, query)), None)
            if target is None:
                return None
            rep = _normalize_repeat(str(target.get("repeat", "")))
            if rep:
                nxt = _next_occurrence(_parse_due(str(target.get("due", now.isoformat()))), rep, now)
                target["due"] = nxt.isoformat(timespec="minutes")
            else:
                target["done"] = True
                target["completed_at"] = now.isoformat(timespec="minutes")
            _save(_trim_done(items))
            return _format_item(target, now)

    def delete(self, query: str) -> int:
        q = query.strip().lower()
        with self._lock:
            items = _load()
            if q == "done":
                kept = [x for x in items if not x.get("done")]
            elif q == "all":
                kept = []
            else:
                kept = [x for x in items if not _matches_query(x, q)]
            removed = len(items) - len(kept)
            if removed:
                _save(kept)
            return removed

    def _check_due(self) -> None:
        now_dt = datetime.now()
        now_str = now_dt.isoformat(timespec="minutes")
        due_items: list[tuple[dict[str, Any], bool]] = []
        with self._lock:
            items = _load()
            if not items:
                return
            changed = False
            for item in items:
                if item.get("done"):
                    continue
                due_raw = str(item.get("due", ""))
                if not due_raw or due_raw > now_str:
                    continue
                changed = True
                try:
                    due_dt = _parse_due(due_raw)
                    missed = (now_dt - due_dt) >= timedelta(minutes=2)
                except Exception:
                    due_dt = now_dt
                    missed = False
                due_items.append((dict(item), missed))
                rep = _normalize_repeat(str(item.get("repeat", "")))
                if rep:
                    item["due"] = _next_occurrence(due_dt, rep, now_dt).isoformat(timespec="minutes")
                else:
                    item["done"] = True
                    item["completed_at"] = now_str
            if changed:
                _save(_trim_done(items))

        for item, missed in due_items:
            self._last_fired = item
            label = str(item.get("text", "Reminder"))
            if item.get("priority") == "high":
                label = f"[HIGH] {label}"
            if missed:
                label = f"{label} (missed — was {_humanize_due(str(item.get('due', '')), now_dt)})"
            if self._on_due:
                self._on_due(label)

    def _loop(self) -> None:
        # Quick initial catch-up check for reminders missed while laptop slept
        if not self._stop.wait(2.0):
            self._check_due()
        while not self._stop.wait(10.0):
            self._check_due()
