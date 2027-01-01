"""Vision-targeted text box locator, DPI-safe clicking, and active text editing for AAKI."""

from __future__ import annotations

import ctypes
import io
import json
import logging
import time
from typing import Any

import mss
from google import genai
from google.genai import types
from PIL import Image

from aaki import key_pool

log = logging.getLogger("aaki.screen_text")

_LOCATE_MODELS = ("gemini-2.5-flash",)

_KEYEVENTF_KEYUP = 0x0002
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_VK_BACK = 0x08
_VK_RETURN = 0x0D
_VK_CONTROL = 0x11
_VK_A = 0x41
_VK_Z = 0x5A

# Remember the most recent detected send button briefly so "yes, send it" can click it.
_last_send_target: dict[str, Any] | None = None
_SEND_TARGET_TTL_S = 90.0


def _capture_primary_screen(max_width: int = 1280, quality: int = 72) -> tuple[bytes, dict[str, int]]:
    """Capture the primary monitor as JPEG bytes plus its virtual desktop bounds."""
    with mss.mss() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        bounds = {
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": int(mon["width"]),
            "height": int(mon["height"]),
        }
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), bounds


def _norm_to_screen(nx: float, ny: float, bounds: dict[str, int]) -> tuple[int, int]:
    """Convert normalized 0..1000 coordinates to physical monitor pixels."""
    cx = max(0.0, min(1000.0, float(nx)))
    cy = max(0.0, min(1000.0, float(ny)))
    sx = bounds["left"] + round((cx / 1000.0) * bounds["width"])
    sy = bounds["top"] + round((cy / 1000.0) * bounds["height"])
    return int(sx), int(sy)


def click_screen(x: int, y: int) -> None:
    """Move cursor to (x, y) and perform a single left click."""
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)
    user32.mouse_event(_MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.02)
    user32.mouse_event(_MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.06)


def _tap_combo(vk_mod: int, vk_key: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk_mod, 0, 0, 0)
    user32.keybd_event(vk_key, 0, 0, 0)
    user32.keybd_event(vk_key, 0, _KEYEVENTF_KEYUP, 0)
    user32.keybd_event(vk_mod, 0, _KEYEVENTF_KEYUP, 0)


def _tap_key(vk: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)


def clear_cached_send_target() -> None:
    global _last_send_target
    _last_send_target = None


def edit_active_text(action: str, count: int = 1, click_send_button: bool = False) -> dict[str, Any]:
    """Perform a clear/undo/delete/select_all/send action in the currently focused text box."""
    act = (action or "").strip().lower().replace("-", "_").replace(" ", "_")
    steps = max(1, min(100, int(count or 1)))

    if act in ("clear", "delete_all", "erase", "erase_all", "wipe"):
        _tap_combo(_VK_CONTROL, _VK_A)
        time.sleep(0.04)
        _tap_key(_VK_BACK)
        return {"ok": True, "action": "clear"}

    if act in ("select_all", "select"):
        _tap_combo(_VK_CONTROL, _VK_A)
        return {"ok": True, "action": "select_all"}

    if act in ("undo", "revert"):
        for i in range(steps):
            _tap_combo(_VK_CONTROL, _VK_Z)
            if i + 1 < steps:
                time.sleep(0.03)
        return {"ok": True, "action": "undo", "count": steps}

    if act in ("delete_word", "delete_last_word", "remove_word"):
        for i in range(steps):
            _tap_combo(_VK_CONTROL, _VK_BACK)
            if i + 1 < steps:
                time.sleep(0.03)
        return {"ok": True, "action": "delete_word", "count": steps}

    if act in ("backspace", "delete", "delete_char", "remove_char"):
        for i in range(steps):
            _tap_key(_VK_BACK)
            if i + 1 < steps:
                time.sleep(0.02)
        return {"ok": True, "action": "backspace", "count": steps}

    if act in ("send", "submit", "enter", "press_enter"):
        global _last_send_target
        if (
            click_send_button
            and _last_send_target
            and (time.monotonic() - _last_send_target["at"]) <= _SEND_TARGET_TTL_S
        ):
            sx = _last_send_target["x"]
            sy = _last_send_target["y"]
            label = _last_send_target.get("label", "Send")
            _last_send_target = None
            click_screen(sx, sy)
            return {"ok": True, "action": "send", "method": "click", "send_label": label}
        _last_send_target = None
        _tap_key(_VK_RETURN)
        return {"ok": True, "action": "send", "method": "enter"}

    return {"ok": False, "error": f"Unknown text edit action: {action}"}


def _build_locate_prompt(target: str) -> str:
    return (
        "Locate the requested text input box in this Windows screenshot.\n"
        f'Requested box: "{target.strip()}"\n'
        "Return ONLY valid JSON with these exact keys:\n"
        "{\n"
        '  "found": boolean,\n'
        '  "label": string (short name of the matched box),\n'
        '  "x": integer (center x of the editable input area, normalized 0..1000),\n'
        '  "y": integer (center y of the editable input area, normalized 0..1000),\n'
        '  "has_send_button": boolean (true if there is an associated Send/Submit/Post/Reply/Arrow send button for this box),\n'
        '  "send_label": string (e.g. "Send", "Submit", "Post", "Reply", or "" if none),\n'
        '  "send_x": integer or null (center x of that send button, normalized 0..1000),\n'
        '  "send_y": integer or null (center y of that send button, normalized 0..1000),\n'
        '  "confidence": number (0.0 to 1.0)\n'
        "}\n"
        "Rules:\n"
        "- Aim (x, y) inside the actual editable text area, NOT on its label or a button.\n"
        "- A plain search bar with a magnifying glass is has_send_button=false unless it clearly sends a message/comment/form.\n"
        "- Chat/message boxes (WhatsApp, Discord, Telegram, Slack, AI chats), comment boxes, email compose, and form reply boxes with a Send/Post/Submit/paper-plane/arrow button are has_send_button=true.\n"
        "- If no matching text input box is visible, set found=false."
    )


def warmup_uia() -> None:
    """Pre-import & initialize UI Automation once on a background thread (avoids 450 ms first-call hit)."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            _ = auto.GetForegroundControl()
    except Exception:
        pass


def _locate_via_uia(target: str) -> dict[str, Any] | None:
    """Fast local Windows UI Automation lookup (~10-40 ms, 0 tokens).

    Scans the foreground window's accessibility tree for a matching Edit / Document /
    ComboBox control plus any nearby Send/Submit/Post/Reply button. Returns None on
    any error or weak match so Gemini Vision handles canvas/unlabeled apps cleanly.
    """
    needle = (target or "").strip().lower()
    if not needle:
        return None
    words = [w for w in needle.replace("_", " ").replace("-", " ").split() if len(w) > 1 and w not in ("the", "box", "field", "input", "bar")]
    try:
        import uiautomation as auto
    except Exception:
        return None

    deadline = time.monotonic() + 0.35
    try:
        with auto.UIAutomationInitializerInThread():
            fg = auto.GetForegroundControl()
            if not fg:
                return None
            edits: list[tuple[float, str, tuple[int, int], Any]] = []
            buttons: list[tuple[str, tuple[int, int]]] = []
            stack: list[tuple[Any, int]] = [(fg, 0)]
            visited = 0

            while stack and visited < 350 and time.monotonic() < deadline:
                ctrl, depth = stack.pop()
                visited += 1
                try:
                    ctype = ctrl.ControlTypeName
                    name = (ctrl.Name or "").strip()
                    auto_id = (ctrl.AutomationId or "").strip()
                    rect = ctrl.BoundingRectangle
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                except Exception:
                    continue

                if w >= 18 and h >= 14:
                    hay = f"{name} {auto_id}".strip().lower()
                    if ctype in ("EditControl", "DocumentControl", "ComboBoxControl") and w >= 40:
                        score = 0.0
                        if needle in hay:
                            score = 1.0
                        elif words:
                            hits = sum(1 for tok in words if tok in hay)
                            if hits > 0:
                                score = 0.55 + 0.40 * (hits / len(words))
                        if score >= 0.55:
                            cx = int((rect.left + rect.right) * 0.5)
                            cy = int((rect.top + rect.bottom) * 0.5)
                            edits.append((score, name or auto_id or target, (cx, cy), rect))
                    elif ctype == "ButtonControl" and name:
                        low = name.lower()
                        if any(k in low for k in ("send", "submit", "post", "reply")):
                            cx = int((rect.left + rect.right) * 0.5)
                            cy = int((rect.top + rect.bottom) * 0.5)
                            buttons.append((name, (cx, cy)))

                if depth < 10:
                    try:
                        children = ctrl.GetChildren()
                        for ch in reversed(children[:40]):
                            stack.append((ch, depth + 1))
                    except Exception:
                        continue

            if not edits:
                return None
            edits.sort(key=lambda e: e[0], reverse=True)
            best_score, label, (sx, sy), rect = edits[0]

            # Look for a nearby Send/Submit/Post/Reply button (within 520px horizontally, 160px vertically)
            has_send = False
            send_label = ""
            send_coords: tuple[int, int] | None = None
            best_dist = 1e9
            for bname, (bx, by) in buttons:
                dx = abs(bx - rect.right)
                dy = abs(by - sy)
                if dx <= 520 and dy <= 160:
                    d = dx + dy * 1.5
                    if d < best_dist:
                        best_dist = d
                        has_send = True
                        send_label = bname
                        send_coords = (bx, by)

            if send_coords is not None:
                global _last_send_target
                _last_send_target = {
                    "x": send_coords[0],
                    "y": send_coords[1],
                    "label": send_label or "Send",
                    "at": time.monotonic(),
                }
            else:
                clear_cached_send_target()

            log.info(
                "Located '%s' via UIA as '%s' at (%d,%d) score=%.2f has_send=%s",
                target,
                label,
                sx,
                sy,
                best_score,
                has_send,
            )
            return {
                "ok": True,
                "found": True,
                "source": "uia",
                "label": label,
                "x": sx,
                "y": sy,
                "confidence": round(min(0.99, best_score), 2),
                "has_send_button": has_send,
                "send_label": send_label,
                "send_coords": send_coords,
            }
    except Exception as exc:
        log.debug("UIA lookup skipped: %s", exc)
        return None


def locate_text_box(target: str) -> dict[str, Any]:
    """Locate a named text box via Windows UI Automation first, falling back to Gemini Vision."""
    cleaned = (target or "").strip()
    if not cleaned:
        return {"ok": False, "error": "No target box description provided."}

    uia_hit = _locate_via_uia(cleaned)
    if uia_hit is not None:
        return uia_hit

    try:
        jpeg_bytes, bounds = _capture_primary_screen()
    except Exception as exc:
        return {"ok": False, "error": f"Screen capture failed: {exc}"}

    prompt = _build_locate_prompt(cleaned)
    image_part = types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg")
    last_err: Exception | None = None

    for model in _LOCATE_MODELS:
        candidates = key_pool.ordered_keys(model)
        for zero_idx, key in candidates:
            idx = zero_idx + 1
            try:
                client = genai.Client(api_key=key)
                resp = client.models.generate_content(
                    model=model,
                    contents=[prompt, image_part],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                raw_text = (getattr(resp, "text", None) or "").strip()
                data = json.loads(raw_text)
                key_pool.mark_healthy(key, model)
                if not isinstance(data, dict) or not data.get("found"):
                    return {
                        "ok": False,
                        "found": False,
                        "error": f"Could not find a visible text box matching '{cleaned}'.",
                    }
                conf = float(data.get("confidence", 0.0) or 0.0)
                if conf < 0.35 or data.get("x") is None or data.get("y") is None:
                    return {
                        "ok": False,
                        "found": False,
                        "confidence": round(conf, 2),
                        "error": f"Low confidence locating '{cleaned}'.",
                    }
                sx, sy = _norm_to_screen(data["x"], data["y"], bounds)
                has_send = bool(data.get("has_send_button"))
                send_label = str(data.get("send_label") or ("Send" if has_send else "")).strip()
                send_coords: tuple[int, int] | None = None
                if has_send and data.get("send_x") is not None and data.get("send_y") is not None:
                    send_coords = _norm_to_screen(data["send_x"], data["send_y"], bounds)
                    global _last_send_target
                    _last_send_target = {
                        "x": send_coords[0],
                        "y": send_coords[1],
                        "label": send_label or "Send",
                        "at": time.monotonic(),
                    }
                else:
                    clear_cached_send_target()
                log.info(
                    "Located '%s' as '%s' at (%d,%d) conf=%.2f has_send=%s (%s, key #%d)",
                    cleaned,
                    data.get("label", cleaned),
                    sx,
                    sy,
                    conf,
                    has_send,
                    model,
                    idx,
                )
                return {
                    "ok": True,
                    "found": True,
                    "label": str(data.get("label") or cleaned),
                    "x": sx,
                    "y": sy,
                    "confidence": round(conf, 2),
                    "has_send_button": has_send,
                    "send_label": send_label,
                    "send_coords": send_coords,
                }
            except Exception as exc:
                last_err = exc
                msg = str(exc).replace("\n", " ")
                low = msg.lower()
                if "404" in msg or "not_found" in low or "no longer available" in low:
                    key_pool.mark_cooldown(key, model, 86400.0)
                elif "429" in msg or "quota" in low or "resource_exhausted" in low:
                    key_pool.mark_cooldown(key, model, 7200.0)
                log.warning("Box locate %s key #%d failed: %s", model, idx, msg[:120])
                continue

    if last_err and key_pool.is_quota_error(last_err):
        return {"ok": False, "error": key_pool.quota_exhausted_message(_LOCATE_MODELS[0])}
    return {"ok": False, "error": f"Vision box lookup failed: {last_err or 'no API key available'}"}
