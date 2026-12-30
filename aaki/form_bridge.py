"""Localhost-only DOM form-filling bridge for the AAKI Zen/Firefox WebExtension.

Listens strictly on 127.0.0.1:47123 (never exposed to the network).
Extracts form fields from the active browser tab, maps them against the local
git-ignored `profile.json` vault using `gemini-2.5-flash`, and fills confident
matches without ever clicking Submit or touching sensitive fields.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import queue
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from google import genai
from google.genai import types

from aaki import key_pool
from aaki.config import ROOT_DIR
from aaki.profile import flat_profile

log = logging.getLogger("aaki.form_bridge")

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 47123
_MODELS = ("gemini-2.5-flash",)

_cmd_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_waiters: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
_waiters_lock = threading.Lock()
_last_poll_at = 0.0
_server: ThreadingHTTPServer | None = None
_server_lock = threading.Lock()


class _BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # keep logs quiet

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json(200, {"ok": True})

    def do_GET(self) -> None:  # noqa: N802
        global _last_poll_at
        if self.path.startswith("/health"):
            self._send_json(200, {"ok": True, "extension_connected": is_extension_connected()})
            return
        if self.path.startswith("/test-form"):
            p = ROOT_DIR / "extension" / "test_form.html"
            if not p.exists():
                self._send_json(404, {"ok": False, "error": "extension/test_form.html not found"})
                return
            html = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if self.path.startswith("/poll"):
            _last_poll_at = time.monotonic()
            try:
                cmd = _cmd_queue.get_nowait()
            except queue.Empty:
                cmd = {"action": "none"}
            self._send_json(200, cmd)
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/trigger"):
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b"{}"
                data = json.loads(body.decode("utf-8"))
                mode = str(data.get("mode") or "fill")
                overwrite = bool(data.get("overwrite", False))
                self._send_json(200, fill_active_form(mode=mode, overwrite=overwrite))
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
            return
        if not self.path.startswith("/result"):
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(body.decode("utf-8"))
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
            return
        req_id = str(data.get("id") or "")
        result = data.get("result") or {}
        with _waiters_lock:
            waiter = _waiters.pop(req_id, None)
        if waiter:
            evt, box = waiter
            box["data"] = result
            evt.set()
        self._send_json(200, {"ok": True})


def start_bridge_server() -> None:
    """Start the localhost-only HTTP bridge daemon thread once."""
    global _server
    with _server_lock:
        if _server is not None:
            return
        try:
            srv = ThreadingHTTPServer((BRIDGE_HOST, BRIDGE_PORT), _BridgeHandler)
            srv.daemon_threads = True
            t = threading.Thread(target=srv.serve_forever, name="aaki-form-bridge", daemon=True)
            t.start()
            _server = srv
            log.info("Form bridge listening on http://%s:%d", BRIDGE_HOST, BRIDGE_PORT)
        except OSError as exc:
            log.warning("Form bridge failed to bind %s:%d: %s", BRIDGE_HOST, BRIDGE_PORT, exc)


def is_extension_connected(max_age_s: float = 12.0) -> bool:
    return _last_poll_at > 0.0 and (time.monotonic() - _last_poll_at) <= max_age_s


def _send_command(action: str, payload: Any = None, timeout_s: float = 8.0) -> dict[str, Any]:
    start_bridge_server()
    req_id = uuid.uuid4().hex
    evt = threading.Event()
    box: dict[str, Any] = {}
    with _waiters_lock:
        _waiters[req_id] = (evt, box)
    _cmd_queue.put({"id": req_id, "action": action, "payload": payload})
    if not evt.wait(timeout=timeout_s):
        with _waiters_lock:
            _waiters.pop(req_id, None)
        return {"ok": False, "error": "Timed out waiting for Zen/Firefox extension."}
    return box.get("data") or {"ok": False, "error": "Empty extension response."}


def _resolve_resume_file(raw_path: str) -> dict[str, str] | None:
    """Resolve a local path or `file:///` URL to a base64 attachment payload (<=10 MB)."""
    rp = (raw_path or "").strip().strip('"').strip("'")
    if not rp:
        return None
    if rp.lower().startswith("file://"):
        parsed = urlparse(rp)
        decoded = unquote(parsed.path)
        if decoded.startswith("/") and len(decoded) >= 3 and decoded[2] == ":":
            decoded = decoded[1:]
        path = Path(decoded)
    else:
        path = Path(rp).expanduser()
    if not path.is_file():
        log.warning("resume_path not found: %s", path)
        return None
    size = path.stat().st_size
    if size <= 0 or size > 10 * 1024 * 1024:
        log.warning("resume_path size out of bounds (%d bytes): %s", size, path)
        return None
    mime = mimetypes.guess_type(path.name)[0] or "application/pdf"
    return {
        "file_name": path.name,
        "mime_type": mime,
        "file_b64": base64.b64encode(path.read_bytes()).decode("ascii"),
    }


_SENSITIVE_RE = re.compile(
    r"\b(?:password|passcode|passwd|otp|one[- ]time|cvv|cvc|card\s*number|credit\s*card|debit\s*card|aadhaar|aadhar|ssn|social\s*security|pan\s*number)\b",
    re.IGNORECASE,
)
_RESUME_LABEL_RE = re.compile(r"\b(?:resume|cv|curriculum\s*vitae)\b", re.IGNORECASE)
_NON_RESUME_FILE_RE = re.compile(r"\b(?:photo|picture|image|avatar|selfie|passport|id\s*proof|license|signature|cover\s*letter)\b", re.IGNORECASE)

# Ordered most-specific -> general so e.g. 'first name' beats 'full name' and 'postal code' beats 'state'.
_LOCAL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("first_name", re.compile(r"\b(?:first|given|fname)\b", re.I)),
    ("last_name", re.compile(r"\b(?:last|surname|family|lname)\b", re.I)),
    ("full_name", re.compile(r"\b(?:full\s*name|your\s*name|applicant\s*name|candidate\s*name|^name$)\b", re.I)),
    ("email", re.compile(r"\b(?:e[- ]?mail)\b", re.I)),
    ("phone", re.compile(r"\b(?:phone|mobile|tel|whatsapp|contact\s*number|cell)\b", re.I)),
    ("dob", re.compile(r"\b(?:date\s*of\s*birth|birth\s*date|dob|birthday)\b", re.I)),
    ("gender", re.compile(r"\b(?:gender|sex)\b", re.I)),
    ("links.github", re.compile(r"\b(?:github)\b", re.I)),
    ("links.linkedin", re.compile(r"\b(?:linkedin)\b", re.I)),
    ("links.portfolio", re.compile(r"\b(?:portfolio|personal\s*site|website)\b", re.I)),
    ("address.postal_code", re.compile(r"\b(?:postal|pin\s*code|pincode|zip\s*code|zipcode|zip)\b", re.I)),
    ("address.city", re.compile(r"\b(?:city|town)\b", re.I)),
    ("address.state", re.compile(r"\b(?:state|province|region)\b", re.I)),
    ("address.country", re.compile(r"\b(?:country|nation)\b", re.I)),
    ("address.line2", re.compile(r"\b(?:address\s*line\s*2|apt|apartment|suite|landmark)\b", re.I)),
    ("address.line1", re.compile(r"\b(?:street\s*address|address\s*line\s*1|street)\b", re.I)),
    ("education.graduation_year", re.compile(r"\b(?:grad(?:uation)?\s*year|passing\s*year|year\s*of\s*pass(?:ing)?|class\s*of)\b", re.I)),
    ("education.degree", re.compile(r"\b(?:degree|qualification|diploma)\b", re.I)),
    ("education.major", re.compile(r"\b(?:major|branch|specialization|stream|field\s*of\s*study)\b", re.I)),
    ("education.institution", re.compile(r"\b(?:college|university|institution|school|alma\s*mater)\b", re.I)),
    ("work.experience_years", re.compile(r"\b(?:years?\s*of\s*experience|experience\s*years|total\s*experience)\b", re.I)),
    ("work.company", re.compile(r"\b(?:company|employer|organization|current\s*company)\b", re.I)),
    ("work.role", re.compile(r"\b(?:job\s*title|role|position|designation)\b", re.I)),
    ("skills", re.compile(r"\b(?:skills|tech\s*stack|technologies)\b", re.I)),
    ("bio", re.compile(r"\b(?:bio|about\s*you|summary|short\s*intro)\b", re.I)),
)
_FULL_ADDR_RE = re.compile(r"\b(?:current\s*address|full\s*address|mailing\s*address|residential\s*address|address)\b", re.I)


def _match_select_option(options: list[dict[str, Any]], want: str) -> str | None:
    target = want.strip().lower()
    if not target:
        return None
    for opt in options:
        txt = str(opt.get("text") or "").strip()
        if txt.lower() == target:
            return txt
    for opt in options:
        val = str(opt.get("value") or "").strip()
        txt = str(opt.get("text") or "").strip()
        if val.lower() == target and txt:
            return txt
    for opt in options:
        txt = str(opt.get("text") or "").strip()
        if target in txt.lower() and txt and not txt.lower().startswith("select"):
            return txt
    return None


def _compose_full_address(profile: dict[str, str]) -> str:
    parts = [
        profile.get("address.line1", ""),
        profile.get("address.line2", ""),
        profile.get("address.city", ""),
        profile.get("address.state", ""),
        profile.get("address.postal_code", ""),
        profile.get("address.country", ""),
    ]
    return ", ".join(p.strip() for p in parts if p and p.strip())


def _match_fields_locally(
    fields: list[dict[str, Any]],
    profile: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic 1Password-style local matcher (<1 ms, 0 tokens).

    Returns (matched_assignments, unmatched_fields_for_llm).
    """
    matched: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    full_addr = _compose_full_address(profile)

    for f in fields:
        idx = f.get("idx")
        if idx is None:
            continue
        ftype = str(f.get("type") or "").lower()
        tag = str(f.get("tag") or "").lower()
        label = str(f.get("label") or "").strip()
        name = str(f.get("name") or "").strip()
        placeholder = str(f.get("placeholder") or "").strip()
        haystack = " | ".join(x for x in (label, name, placeholder) if x)

        if _SENSITIVE_RE.search(haystack):
            continue

        # Resume / CV file inputs: attach locally only if clearly Resume/CV.
        if ftype == "file":
            if profile.get("resume_path") and _RESUME_LABEL_RE.search(haystack) and not _NON_RESUME_FILE_RE.search(haystack):
                matched.append({"idx": int(idx), "label": label or name or "Resume", "value": "__RESUME__", "confidence": 0.99})
            continue

        # Radio buttons (e.g. Gender: Male / Female / Other)
        if ftype == "radio":
            opt_val = str(f.get("option_value") or "").strip().lower()
            gender = profile.get("gender", "").strip().lower()
            if gender and opt_val and (opt_val == gender or label.lower() == gender) and _LOCAL_RULES[6][1].search(haystack):
                matched.append({"idx": int(idx), "label": label or opt_val, "value": "true", "confidence": 0.96})
                continue
            unmatched.append(f)
            continue

        # Exact input[type="email"] / [type="tel"] shortcut
        cand_key: str | None = None
        if ftype == "email" and profile.get("email"):
            cand_key = "email"
        elif ftype == "tel" and profile.get("phone"):
            cand_key = "phone"
        else:
            for pkey, pat in _LOCAL_RULES:
                if pat.search(haystack):
                    cand_key = pkey
                    break

        value = profile.get(cand_key, "") if cand_key else ""
        if not value and full_addr and _FULL_ADDR_RE.search(haystack) and (tag == "textarea" or not cand_key):
            value = full_addr

        if not value:
            unmatched.append(f)
            continue

        if tag == "select":
            opt_text = _match_select_option(f.get("options") or [], value)
            if not opt_text:
                unmatched.append(f)
                continue
            value = opt_text

        matched.append({"idx": int(idx), "label": label or name or cand_key or ftype, "value": value, "confidence": 0.95})

    return matched, unmatched


def _map_fields_with_gemini(
    fields: list[dict[str, Any]],
    profile: dict[str, str],
) -> list[dict[str, Any]]:
    prompt = (
        "Match these web form fields against the user's profile values.\n"
        "Return ONLY valid JSON: an array of objects with keys:\n"
        '  { "idx": integer, "label": string, "value": string, "confidence": number }\n'
        "Rules:\n"
        "- Only include a field when the profile genuinely contains the answer.\n"
        "- For <select> fields with options, pick the exact matching option text.\n"
        "- For radio/checkbox inputs (e.g. Male/Female/Other), set value to 'true' for the matching option and omit non-matching options.\n"
        "- For type='file' inputs: ONLY if the field specifically asks for a Resume or CV (NOT photo/picture/avatar/ID/passport) AND profile contains resume_path, set value to '__RESUME__'.\n"
        "- Never invent missing info; omit unknown fields.\n"
        "- Never fill passwords, OTPs, card numbers, or government IDs.\n\n"
        f"Profile:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
        f"Form fields:\n{json.dumps(fields, ensure_ascii=False)}"
    )
    last_err: Exception | None = None
    for model in _MODELS:
        for zero_idx, key in key_pool.ordered_keys(model):
            idx = zero_idx + 1
            try:
                client = genai.Client(api_key=key)
                resp = client.models.generate_content(
                    model=model,
                    contents=[prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                raw = (getattr(resp, "text", None) or "").strip()
                parsed = json.loads(raw)
                key_pool.mark_healthy(key, model)
                if not isinstance(parsed, list):
                    return []
                log.info("Form mapped %d assignments with %s (key #%d).", len(parsed), model, idx)
                return [
                    a for a in parsed
                    if isinstance(a, dict)
                    and a.get("idx") is not None
                    and str(a.get("value") or "").strip()
                    and float(a.get("confidence", 0.0) or 0.0) >= 0.55
                ]
            except Exception as exc:
                last_err = exc
                msg = str(exc).replace("\n", " ")
                low = msg.lower()
                if "404" in msg or "not_found" in low or "no longer available" in low:
                    key_pool.mark_cooldown(key, model, 86400.0)
                elif "429" in msg or "quota" in low or "resource_exhausted" in low:
                    key_pool.mark_cooldown(key, model, 7200.0)
                log.warning("Form map %s key #%d failed: %s", model, idx, msg[:120])
                continue
    if last_err:
        raise last_err
    return []


def fill_active_form(mode: str = "fill", overwrite: bool = False) -> dict[str, Any]:
    """Inspect, fill, or undo the active browser tab's form via the Zen/Firefox extension."""
    start_bridge_server()
    if not is_extension_connected():
        # Give a briefly reconnecting extension up to 2.5s to poll in.
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and not is_extension_connected():
            time.sleep(0.15)
    if not is_extension_connected():
        log.warning("fill_active_form(%s): extension not connected.", mode)
        return {
            "ok": False,
            "error": (
                "Zen/Firefox extension isn't connected yet. Open "
                "about:debugging#/runtime/this-firefox -> Load Temporary Add-on -> "
                "select extension/manifest.json inside the AAKI folder."
            ),
        }

    act = (mode or "fill").strip().lower()
    if act == "undo":
        res = _send_command("undo")
        log.info("fill_active_form(undo): %s", res)
        return res

    extracted = _send_command("extract")
    if not extracted.get("ok"):
        log.warning("fill_active_form(%s) extract failed: %s", mode, extracted.get("error"))
        return extracted
    fields = extracted.get("fields") or []
    log.info("fill_active_form(%s): extracted %d fields from %s", mode, len(fields), extracted.get("url", ""))
    if not fields:
        return {"ok": False, "error": "No fillable form fields found on the active tab."}

    if act == "inspect":
        return {
            "ok": True,
            "title": extracted.get("title", ""),
            "field_count": len(fields),
            "fields": [f.get("label") or f.get("name") or f.get("type") for f in fields[:30]],
        }

    prof = flat_profile()
    if not prof:
        return {
            "ok": False,
            "error": "Your profile.json is empty. Tell me your details (e.g. name, email, phone) or edit profile.json first.",
        }

    local_matches, unmatched = _match_fields_locally(fields, prof)
    llm_matches: list[dict[str, Any]] = []
    if unmatched:
        try:
            llm_matches = _map_fields_with_gemini(unmatched, prof)
        except Exception as exc:
            # Never fail a form fill if our local 0-token matcher already nailed fields!
            if local_matches:
                log.warning("Gemini fallback skipped (%s); proceeding with %d local matches.", exc, len(local_matches))
            else:
                msg = (
                    key_pool.quota_exhausted_message(_MODELS[0])
                    if key_pool.is_quota_error(exc)
                    else f"Failed to map form fields: {exc}"
                )
                return {"ok": False, "error": msg}

    assignments = local_matches + llm_matches
    log.info(
        "Form mapped locally=%d/%d (0 tokens), gemini=%d (unmatched=%d).",
        len(local_matches),
        len(fields),
        len(llm_matches),
        len(unmatched),
    )

    if not assignments:
        return {
            "ok": True,
            "filled_count": 0,
            "skipped_count": len(fields),
            "skipped_labels": [f.get("label") or f.get("name") for f in fields[:12]],
            "note": "No matching profile details found for this form.",
        }

    # Expand any __RESUME__ marker (or any file-type assignment) into real bytes for DataTransfer upload.
    file_field_idxs = {int(f["idx"]) for f in fields if str(f.get("type") or "").lower() == "file" and f.get("idx") is not None}
    resume_payload: dict[str, str] | None = None
    hydrated: list[dict[str, Any]] = []
    for entry in assignments:
        idx_val = int(entry.get("idx", -1))
        val_str = str(entry.get("value") or "").strip()
        if val_str == "__RESUME__" or idx_val in file_field_idxs:
            if resume_payload is None:
                resume_payload = _resolve_resume_file(prof.get("resume_path", ""))
            if not resume_payload:
                log.warning("Could not resolve resume_path for file field idx=%s", idx_val)
                continue
            log.info("Attaching resume '%s' (%d b64 chars) to field idx=%s", resume_payload["file_name"], len(resume_payload["file_b64"]), idx_val)
            hydrated.append({**entry, "file": resume_payload})
        else:
            hydrated.append(entry)
    assignments = hydrated

    fill_res = _send_command("fill", payload={"assignments": assignments, "overwrite": bool(overwrite)})
    log.info(
        "fill_active_form(%s) result: filled=%d kept=%d skipped=%d errors=%s",
        mode,
        len(fill_res.get("filled") or []),
        len(fill_res.get("kept_existing") or []),
        len(fill_res.get("skipped") or []),
        fill_res.get("errors") or [],
    )
    if not fill_res.get("ok"):
        return fill_res

    filled_labels = fill_res.get("filled") or []
    kept_existing = fill_res.get("kept_existing") or []
    filled_set = {str(x).lower() for x in filled_labels}
    kept_set = {str(x).lower() for x in kept_existing}
    skipped_labels = [
        str(f.get("label") or f.get("name") or f.get("type"))
        for f in fields
        if str(f.get("label") or f.get("name") or f.get("type")).lower() not in filled_set
        and str(f.get("label") or f.get("name") or f.get("type")).lower() not in kept_set
    ]
    return {
        "ok": True,
        "title": extracted.get("title", ""),
        "filled_count": len(filled_labels),
        "filled_labels": filled_labels[:20],
        "kept_existing_count": len(kept_existing),
        "kept_existing_labels": kept_existing[:12],
        "skipped_count": len(skipped_labels),
        "skipped_labels": skipped_labels[:12],
        "note": "Filled matching empty fields only — never submitted. Say 'undo that form' to revert. Ask the user to review before submitting.",
    }


def list_browser_tabs() -> dict[str, Any]:
    """List open tabs in Zen/Firefox via the local extension bridge."""
    start_bridge_server()
    if not is_extension_connected():
        return {"ok": False, "error": "Zen/Firefox extension is not connected."}
    return _send_command("list_tabs")


def switch_browser_tab(query: str = "last") -> dict[str, Any]:
    """Switch to the last-used tab or a named/URL background tab in Zen/Firefox."""
    start_bridge_server()
    if not is_extension_connected():
        # Clean Ctrl+Tab fallback for the active browser when requesting last tab.
        q = (query or "last").strip().lower()
        if q in ("", "last", "previous", "prev", "back"):
            import ctypes

            user32 = ctypes.windll.user32
            user32.keybd_event(0x11, 0, 0, 0)  # Ctrl
            user32.keybd_event(0x09, 0, 0, 0)  # Tab
            user32.keybd_event(0x09, 0, 2, 0)
            user32.keybd_event(0x11, 0, 2, 0)
            return {"ok": True, "method": "ctrl_tab_fallback"}
        return {"ok": False, "error": "Zen/Firefox extension is not connected."}
    return _send_command("switch_tab", payload={"query": (query or "last").strip()})
