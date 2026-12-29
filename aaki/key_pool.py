"""Shared per-model Gemini API key pool with persistent cooldowns & healthy-key memory.

Stores only SHA-256 key hashes (never secrets) in `aaki_state.json` under:
  - `model_key_cooldowns`: {"<hash>:<model>": unix_expiry_ts}
  - `last_healthy_key`:    {"<model>": "<hash>"}

A quota error on `gemini-live-1` NEVER cools down the same key for
`gemini-2.5-flash` dictation (and vice versa), and the last healthy key for
each model is tried first to skip wasted failed handshakes.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

from aaki.config import get_api_keys, load_state, save_state

_LOCK = threading.Lock()


def key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def _slot_key(kh: str, model: str) -> str:
    return f"{kh}:{model.strip().lower()}"


def _load_clean_cooldowns(state: dict[str, Any], now: float) -> dict[str, float]:
    raw = state.get("model_key_cooldowns") or {}
    return {k: float(v) for k, v in raw.items() if float(v) > now}


def mark_cooldown(api_key: str, model: str, seconds: float = 7200.0) -> None:
    sk = _slot_key(key_hash(api_key), model)
    now = time.time()
    with _LOCK:
        state = load_state()
        cds = _load_clean_cooldowns(state, now)
        cds[sk] = now + float(seconds)
        state["model_key_cooldowns"] = cds
        save_state(state)


def mark_healthy(api_key: str, model: str) -> None:
    kh = key_hash(api_key)
    m = model.strip().lower()
    sk = _slot_key(kh, m)
    now = time.time()
    with _LOCK:
        state = load_state()
        cds = _load_clean_cooldowns(state, now)
        changed = cds.pop(sk, None) is not None
        last_map = dict(state.get("last_healthy_key") or {})
        if last_map.get(m) != kh:
            last_map[m] = kh
            state["last_healthy_key"] = last_map
            changed = True
        if changed:
            state["model_key_cooldowns"] = cds
            save_state(state)


def ordered_keys(model: str) -> list[tuple[int, str]]:
    """Return [(0-based idx, api_key)] prioritized by last healthy key, then non-cooling keys."""
    keys = get_api_keys()
    if not keys:
        return []
    m = model.strip().lower()
    now = time.time()
    with _LOCK:
        state = load_state()
        cds = _load_clean_cooldowns(state, now)
        preferred = str((state.get("last_healthy_key") or {}).get(m, ""))

    avail = [(i, k) for i, k in enumerate(keys) if now >= cds.get(_slot_key(key_hash(k), m), 0.0)]
    if not avail:
        # Every key is cooling for this model — still retry oldest cooldown first!
        avail = sorted(
            enumerate(keys),
            key=lambda ik: cds.get(_slot_key(key_hash(ik[1]), m), 0.0),
        )
    elif preferred:
        # Move the last healthy key for this model to the very front
        avail.sort(key=lambda ik: 0 if key_hash(ik[1]) == preferred else 1)
    return avail


def key_status(model: str, active_index: int = 0) -> dict[str, Any]:
    """Return non-secret per-model health summary for diagnostics."""
    keys = get_api_keys()
    total = len(keys)
    m = model.strip().lower()
    now = time.time()
    with _LOCK:
        state = load_state()
        cds = _load_clean_cooldowns(state, now)
        preferred = str((state.get("last_healthy_key") or {}).get(m, ""))

    cooling = [i + 1 for i, k in enumerate(keys) if now < cds.get(_slot_key(key_hash(k), m), 0.0)]
    active = active_index if 1 <= active_index <= total else 0
    if not active and preferred:
        active = next((i + 1 for i, k in enumerate(keys) if key_hash(k) == preferred), 0)
    if not active and total:
        active = 1
    avail = total - len(cooling)
    summary = (
        f"API key #{active} of {total} for {model}"
        + (
            f" ({len(cooling)} cooling down: {', '.join(f'#{n}' for n in cooling)})"
            if cooling
            else " (all keys ready)"
        )
        if total
        else "No API keys configured"
    )
    return {
        "model": model,
        "active_key_number": active,
        "total_keys": total,
        "available_keys": avail,
        "cooling_down_keys": cooling,
        "summary": summary,
    }


def is_quota_error(exc: Exception) -> bool:
    """Return True when an exception indicates Gemini rate-limit / quota exhaustion."""
    msg = str(exc).lower()
    return any(tok in msg for tok in ("429", "quota", "resource_exhausted", "rate limit", "rate_limit"))


def seconds_until_next_key(model: str) -> float:
    """Return seconds until the earliest cooling key for `model` frees up (0 if one is ready)."""
    keys = get_api_keys()
    if not keys:
        return 0.0
    m = model.strip().lower()
    now = time.time()
    with _LOCK:
        state = load_state()
        cds = _load_clean_cooldowns(state, now)
    rem = [cds.get(_slot_key(key_hash(k), m), 0.0) - now for k in keys]
    if any(r <= 0.0 for r in rem):
        return 0.0
    return max(0.0, min(rem))


def format_wait(seconds: float) -> str:
    """Format a cooldown wait time nicely for humans."""
    sec = max(1, int(round(seconds)))
    if sec < 90:
        return f"{sec} sec"
    mins = max(1, round(sec / 60))
    if mins < 90:
        return f"{mins} min"
    hrs = round(sec / 3600, 1)
    return f"{hrs:g} hr"


def quota_exhausted_message(model: str) -> str:
    """Friendly, consistent message when all keys for `model` are rate-limited."""
    total = len(get_api_keys())
    wait_s = seconds_until_next_key(model)
    eta = f" Next retry in ~{format_wait(wait_s)}." if wait_s > 0 else " Try again in a minute."
    if total <= 1:
        return f"Gemini rate limit reached for {model}.{eta}"
    return f"All {total} Gemini keys are resting for {model}.{eta}"
