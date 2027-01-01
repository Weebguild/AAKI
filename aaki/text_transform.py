"""Selected-Text Magic for AAKI — non-destructive capture + fast Groq/Gemini transforms.

Supports rewrite, fix_grammar, summarize, translate, explain, and reply directly
on highlighted text (falling back cleanly to the active clipboard).
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from typing import Any

import httpx
import pyperclip
from google import genai
from google.genai import types

from aaki import key_pool
from aaki.config import get_api_keys, get_groq_api_key

log = logging.getLogger("aaki.text_transform")

_GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_GROQ_MODEL = "qwen/qwen3.8-27b"
_MAX_INPUT_CHARS = 4000

_VK_CONTROL = 0x11
_VK_C = 0x43
_VK_V = 0x56
_KEYEVENTF_KEYUP = 0x0002

_ACTION_PROMPTS = {
    "rewrite": "Rewrite the text according to the user's instruction while preserving the core meaning.",
    "fix_grammar": "Fix grammar, spelling, and punctuation only. Keep the author's tone and wording as close as possible.",
    "summarize": "Summarize the text concisely in 1-3 crisp sentences suitable to read aloud.",
    "translate": "Translate the text accurately into the requested language (default English if unspecified).",
    "explain": "Explain clearly and briefly what this text means in 1-3 plain sentences.",
    "reply": "Draft a natural, concise reply to the message following the user's instruction.",
}


def _send_ctrl_key(vk: int) -> None:
    if sys.platform != "win32":
        return
    u = ctypes.windll.user32
    u.keybd_event(_VK_CONTROL, 0, 0, 0)
    u.keybd_event(vk, 0, 0, 0)
    u.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    u.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)


def capture_selected_or_clipboard(clip_history: Any = None) -> tuple[str, str]:
    """Non-destructively read highlighted text via Ctrl+C; falls back to current clipboard.

    Returns (text, source) where source is 'selection' or 'clipboard'.
    """
    saved_clip = ""
    try:
        saved_clip = pyperclip.paste() or ""
    except Exception:
        pass

    if sys.platform == "win32":
        u = ctypes.windll.user32
        seq_before = int(u.GetClipboardSequenceNumber())
        _send_ctrl_key(_VK_C)
        deadline = time.monotonic() + 0.18
        while time.monotonic() < deadline:
            if int(u.GetClipboardSequenceNumber()) != seq_before:
                break
            time.sleep(0.015)
        if int(u.GetClipboardSequenceNumber()) != seq_before:
            try:
                selected = pyperclip.paste() or ""
            except Exception:
                selected = ""
            # Restore user's original clipboard without triggering ClipboardHistory.
            if saved_clip != selected:
                if clip_history is not None:
                    clip_history.ignore_once(saved_clip)
                try:
                    pyperclip.copy(saved_clip)
                except Exception:
                    pass
            if selected.strip():
                return selected.strip(), "selection"

    if saved_clip.strip():
        return saved_clip.strip(), "clipboard"
    return "", "none"


def paste_text_safely(text: str, clip_history: Any = None, restore_clipboard: bool = True) -> None:
    """Paste `text` into the focused box, optionally restoring the prior clipboard."""
    prev = ""
    if restore_clipboard:
        try:
            prev = pyperclip.paste() or ""
        except Exception:
            pass
    if clip_history is not None:
        clip_history.ignore_once(text)
    pyperclip.copy(text)
    time.sleep(0.04)
    _send_ctrl_key(_VK_V)
    if restore_clipboard:
        time.sleep(0.14)
        if clip_history is not None:
            clip_history.ignore_once(prev)
        try:
            pyperclip.copy(prev)
        except Exception:
            pass


def _call_groq(system_prompt: str, user_prompt: str, timeout_s: float = 8.0) -> str | None:
    groq_key = get_groq_api_key()
    if not groq_key:
        return None
    try:
        with httpx.Client(timeout=timeout_s) as client:
            r = client.post(
                _GROQ_CHAT_URL,
                headers={"Authorization": f"Bearer {groq_key}"},
                json={
                    "model": _GROQ_MODEL,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.25,
                    "max_tokens": 1024,
                },
            )
            r.raise_for_status()
            data = r.json()
            msg = data["choices"][0]["message"]["content"].strip()
            return msg or None
    except Exception as exc:
        log.warning("Groq text_transform failed, falling back to Gemini: %s", exc)
        return None


def _call_gemini(system_prompt: str, user_prompt: str) -> str:
    keys = get_api_keys()
    if not keys:
        raise RuntimeError("No Gemini API keys configured.")
    last_exc: Exception | None = None
    for idx, key in key_pool.ordered_keys(keys, scope="text_transform"):
        try:
            client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
            resp = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.25,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
            out = (resp.text or "").strip()
            if out:
                return out
        except Exception as exc:
            last_exc = exc
            if key_pool.is_quota_error(exc):
                key_pool.mark_cooldown(idx, scope="text_transform", exc=exc)
                continue
            raise
    raise last_exc or RuntimeError("All text_transform providers failed.")


def transform_text(
    action: str = "rewrite",
    instruction: str = "",
    output_mode: str = "replace",
    clip_history: Any = None,
) -> dict[str, Any]:
    """Capture highlighted text (or clipboard), transform it fast, and route output safely."""
    act = (action or "rewrite").strip().lower()
    if act not in _ACTION_PROMPTS:
        act = "rewrite"
    mode = (output_mode or "replace").strip().lower()
    if act in ("summarize", "explain") and output_mode == "replace":
        mode = "speak"

    src_text, source = capture_selected_or_clipboard(clip_history=clip_history)
    if not src_text:
        return {"ok": False, "error": "No highlighted text or clipboard text found."}
    if len(src_text) > _MAX_INPUT_CHARS:
        return {
            "ok": False,
            "error": f"Text is too long ({len(src_text)} chars; max {_MAX_INPUT_CHARS}). Left untouched.",
        }

    system_prompt = (
        "You are a fast, precise writing assistant. "
        f"{_ACTION_PROMPTS[act]} "
        "Return ONLY the final transformed text — no quotes, no markdown code fences, no preamble, no explanation."
    )
    user_prompt = f"Instruction: {instruction.strip()}\n\nText:\n{src_text}" if instruction.strip() else src_text

    t0 = time.perf_counter()
    provider = "groq"
    result = _call_groq(system_prompt, user_prompt)
    if result is None:
        provider = "gemini"
        try:
            result = _call_gemini(system_prompt, user_prompt)
        except Exception as exc:
            return {"ok": False, "error": f"Transform failed (original text untouched): {exc}"}
    elapsed_ms = round((time.perf_counter() - t0) * 1000)

    if mode == "replace" and source == "selection":
        paste_text_safely(result, clip_history=clip_history, restore_clipboard=True)
        applied = "replaced_selection"
    elif mode in ("replace", "paste"):
        paste_text_safely(result, clip_history=clip_history, restore_clipboard=True)
        applied = "pasted"
    elif mode == "copy":
        if clip_history is not None:
            clip_history.ignore_once(result)
        pyperclip.copy(result)
        applied = "copied"
    else:
        applied = "speak"

    return {
        "ok": True,
        "action": act,
        "source": source,
        "applied": applied,
        "provider": provider,
        "ms": elapsed_ms,
        "result": result,
    }
