"""Local personal profile vault for AAKI form filling (git-ignored `profile.json`).

Stores only non-sensitive autofill details (name, email, phone, address, education,
work, links, short bio, custom Q&A snippets). Hard-blocks passwords, OTPs, card
numbers, and government IDs.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from aaki.config import ROOT_DIR

log = logging.getLogger("aaki.profile")

PROFILE_PATH = ROOT_DIR / "profile.json"
EXAMPLE_PATH = ROOT_DIR / "profile.example.json"

_LOCK = threading.Lock()

_BLOCKED_PARTS = (
    "password",
    "passwd",
    "pwd",
    "otp",
    "cvv",
    "cvc",
    "card_number",
    "cardnumber",
    "credit_card",
    "debit_card",
    "ssn",
    "aadhaar",
    "aadhar",
    "pan_number",
    "secret",
    "token",
    "api_key",
)


def _is_blocked_key(key: str) -> bool:
    low = (key or "").strip().lower().replace("-", "_").replace(" ", "_")
    return any(part in low for part in _BLOCKED_PARTS)


def _default_profile() -> dict[str, Any]:
    if EXAMPLE_PATH.exists():
        try:
            data = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "full_name": "",
        "first_name": "",
        "last_name": "",
        "email": "",
        "phone": "",
        "dob": "",
        "gender": "",
        "address": {"line1": "", "line2": "", "city": "", "state": "", "postal_code": "", "country": ""},
        "education": {"institution": "", "degree": "", "major": "", "graduation_year": ""},
        "work": {"company": "", "role": "", "experience_years": ""},
        "links": {"github": "", "linkedin": "", "portfolio": ""},
        "bio": "",
        "skills": "",
        "resume_path": "",
        "custom": {},
    }


def load_profile() -> dict[str, Any]:
    """Load `profile.json`, falling back to the empty template if missing."""
    with _LOCK:
        if not PROFILE_PATH.exists():
            return _default_profile()
        try:
            raw = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else _default_profile()
        except Exception as exc:
            log.warning("Invalid JSON in profile.json (%s); falling back to empty template.", exc)
            return _default_profile()


def save_profile(data: dict[str, Any]) -> None:
    """Persist `profile.json` locally."""
    with _LOCK:
        PROFILE_PATH.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


def set_profile_field(key: str, value: str) -> dict[str, Any]:
    """Set a top-level or dotted field (e.g. `email`, `address.city`, `custom.branch`)."""
    cleaned_key = (key or "").strip()
    if not cleaned_key:
        return {"ok": False, "error": "Provide a field name."}
    if _is_blocked_key(cleaned_key):
        return {
            "ok": False,
            "error": f"Refused to save sensitive field '{cleaned_key}' in profile.json.",
        }
    parts = [p.strip() for p in cleaned_key.split(".") if p.strip()]
    if not parts:
        return {"ok": False, "error": "Invalid field name."}

    data = load_profile()
    cur: dict[str, Any] = data
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = str(value).strip()
    save_profile(data)
    return {"ok": True, "field": ".".join(parts), "saved": True}


def delete_profile_field(key: str) -> dict[str, Any]:
    """Clear/remove a top-level or dotted field from `profile.json`."""
    cleaned_key = (key or "").strip()
    parts = [p.strip() for p in cleaned_key.split(".") if p.strip()]
    if not parts:
        return {"ok": False, "error": "Provide a field name."}
    data = load_profile()
    cur: Any = data
    for p in parts[:-1]:
        if not isinstance(cur, dict) or p not in cur:
            return {"ok": False, "error": f"Field not found: {cleaned_key}"}
        cur = cur[p]
    if not isinstance(cur, dict) or parts[-1] not in cur:
        return {"ok": False, "error": f"Field not found: {cleaned_key}"}
    if isinstance(cur[parts[-1]], str):
        cur[parts[-1]] = ""
    else:
        del cur[parts[-1]]
    save_profile(data)
    return {"ok": True, "field": ".".join(parts), "deleted": True}


def flat_profile(profile: dict[str, Any] | None = None) -> dict[str, str]:
    """Return a flat dict of only non-empty safe fields, ready for form mapping."""
    data = profile if profile is not None else load_profile()
    out: dict[str, str] = {}

    def _walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                key = f"{prefix}.{k}" if prefix else str(k)
                _walk(v, key)
        elif node is not None:
            val = str(node).strip()
            if val and not _is_blocked_key(prefix):
                out[prefix] = val

    _walk(data, "")
    return out


def profile_summary() -> dict[str, Any]:
    """Return which profile fields are filled without exposing values."""
    filled = sorted(flat_profile().keys())
    return {
        "exists": PROFILE_PATH.exists(),
        "path": str(PROFILE_PATH),
        "filled_count": len(filled),
        "filled_fields": filled,
    }
