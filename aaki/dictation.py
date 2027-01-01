"""Wispr-Flow-grade fast dictation: Groq Whisper Turbo primary + Gemini Flash fallback.

Features:
  - Sub-second primary STT via Groq `whisper-large-v3-turbo` over a warm keep-alive
    `httpx.Client` (automatic seamless fallback to `gemini-2.5-flash` with `thinking_budget=0`).
  - Personal vocabulary dictionary auto-loaded from `profile.json` (`full_name`, `skills`,
    `AAKI`, `Weebguild`).
  - Active-app context detection (chat vs email/docs vs code) for natural formatting.
  - Self-corrections, filler cleanup, trailing `"send it"` detection, and clipboard-preserving paste.
"""

from __future__ import annotations

import ctypes
import io
import logging
import re
import threading
import time
import wave
from typing import Callable

import httpx
import numpy as np
import pyperclip
import sounddevice as sd
from google import genai
from google.genai import types

from aaki import key_pool
from aaki.config import get_api_keys, get_groq_api_key
from aaki.profile import PROFILE_PATH, flat_profile

log = logging.getLogger("aaki.dictation")

_SAMPLE_RATE = 16000
_CHUNK_FRAMES = 640  # 40 ms
_MAX_SECONDS = 45.0
_SILENCE_STOP_S = 1.20
_INITIAL_WAIT_S = 6.0
_SPEECH_RMS_THRESHOLD = 0.008
_MODELS = ("gemini-2.5-flash",)
_GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
_GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_GROQ_MODEL = "whisper-large-v3-turbo"
_GROQ_FIX_MODEL = "qwen/qwen3.8-27b"

# Unambiguous self-correction phrases only — avoids false positives on 'actually'/'sorry'/'i mean'.
_SELF_CORRECTION_RE = re.compile(
    r"\b(?:scratch\s+that|no\s+wait|wait\s+no|make\s+that|never\s+mind|nevermind|cancel\s+that|erase\s+that|forget\s+that|change\s+that\s+to)\b",
    re.IGNORECASE,
)

_groq_client: httpx.Client | None = None
_groq_lock = threading.Lock()
_client_cache: dict[str, genai.Client] = {}
_client_lock = threading.Lock()
_dict_cache: tuple[float, str] = (0.0, "")

_SEND_SUFFIX_RE = re.compile(
    r"[\s,.;:!?-]*(?:and\s+)?(?:send\s+it|hit\s+enter|press\s+enter|submit\s+it|send\s+that|hit\s+send|send)\s*[.!?]*$",
    re.IGNORECASE,
)

_LEADING_CUE_RE = re.compile(
    r"^\s*(?:go\s+ahead|got\s+it|let'?s\s+go|sure|okay|ok|alright|ready|all\s+right)[.,!?\s—-]+",
    re.IGNORECASE,
)

_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL = 0x11
_VK_V = 0x56
_VK_RETURN = 0x0D


def _get_groq_client() -> httpx.Client:
    global _groq_client
    with _groq_lock:
        if _groq_client is None:
            _groq_client = httpx.Client(
                timeout=httpx.Timeout(connect=2.5, read=4.5, write=5.0, pool=2.0),
                limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=120.0),
            )
        return _groq_client


def _get_gemini_client(api_key: str) -> genai.Client:
    with _client_lock:
        cli = _client_cache.get(api_key)
        if cli is None:
            cli = genai.Client(api_key=api_key)
            _client_cache[api_key] = cli
        return cli


def _get_active_app_mode() -> tuple[str, str]:
    """Return (window_title, mode) where mode is 'chat', 'code', 'email', or 'general'."""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return "", "general"
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return "", "general"
        buf = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
    except Exception:
        return "", "general"
    low = title.lower()
    if any(w in low for w in ("whatsapp", "discord", "telegram", "slack", "messages", "messenger")):
        return title, "chat"
    if any(w in low for w in ("visual studio code", "vscode", "cursor", "terminal", "powershell", "cmd")):
        return title, "code"
    if any(w in low for w in ("gmail", "outlook", "mail", "google docs", "notion", "word")):
        return title, "email"
    return title, "general"


def _build_dictionary_hint() -> str:
    """Build a compact personal vocabulary hint cached by profile.json mtime."""
    global _dict_cache
    try:
        mtime = PROFILE_PATH.stat().st_mtime if PROFILE_PATH.exists() else 0.0
    except Exception:
        mtime = 0.0
    if _dict_cache[1] and _dict_cache[0] == mtime:
        return _dict_cache[1]
    terms: list[str] = ["AAKI", "Weebguild", "PySide6", "Wispr Flow"]
    try:
        prof = flat_profile()
        full_name = prof.get("full_name", "").strip()
        if full_name:
            terms.append(full_name)
        skills = prof.get("skills", "")
        for part in skills.split(","):
            tok = part.strip()
            if tok and tok not in terms and len(tok) <= 28:
                terms.append(tok)
    except Exception:
        pass
    hint = ", ".join(terms)[:220]
    _dict_cache = (mtime, hint)
    return hint


def _build_gemini_prompt(app_title: str, app_mode: str, vocab: str) -> str:
    style_rule = {
        "chat": "Use natural, concise casual chat tone (skip stiff trailing period on short messages).",
        "code": "Preserve technical terms, identifiers, filenames, and developer casing accurately.",
        "email": "Use crisp, polished sentence casing and proper paragraph punctuation.",
        "general": "Use clean, natural punctuation and capitalization.",
    }.get(app_mode, "Use clean, natural punctuation and capitalization.")
    app_line = f"Active app: {app_title}\n" if app_title else ""
    vocab_line = f"Custom vocabulary/spelling hints: {vocab}\n" if vocab else ""
    return (
        "Transcribe this audio cleanly and verbatim.\n"
        "- Remove obvious filler stutters ('um', 'uh').\n"
        "- If the speaker explicitly corrects themselves mid-sentence (e.g. 'meet at 5, actually 6'), output only the corrected final version.\n"
        f"- {style_rule}\n"
        f"{app_line}{vocab_line}"
        "Output ONLY the final transcribed text — no quotes, no commentary, no markdown."
    )


def _apply_chat_polish(text: str, app_mode: str) -> str:
    """Subtle Wispr-Flow-style touch: drop stiff trailing period on short single-line chats."""
    if app_mode == "chat" and "\n" not in text and len(text) < 80 and text.endswith(".") and not text.endswith("..."):
        return text[:-1]
    return text


def _encode_audio(pcm_int16: np.ndarray, sample_rate: int = _SAMPLE_RATE) -> tuple[bytes, str, str]:
    """Encode 16 kHz mono PCM to lossless FLAC (smaller & faster upload), with WAV fallback."""
    try:
        import soundfile as sf

        buf = io.BytesIO()
        sf.write(buf, pcm_int16, sample_rate, format="FLAC", subtype="PCM_16")
        return buf.getvalue(), "audio.flac", "audio/flac"
    except Exception:
        return _pcm_to_wav_bytes(pcm_int16, sample_rate), "audio.wav", "audio/wav"


def _pcm_to_wav_bytes(pcm_int16: np.ndarray, sample_rate: int = _SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


def _split_send_command(text: str) -> tuple[str, bool]:
    """Strip a spoken trailing send command (e.g. '... and send it') and return (clean_text, should_send)."""
    m = _SEND_SUFFIX_RE.search(text)
    if not m:
        return text, False
    prefix = text[: m.start()].rstrip(" ,;:-")
    if len(prefix) < 2:
        return text, False
    return prefix, True


def _strip_leaked_cue(text: str, from_voice: bool) -> str:
    """Strip AAKI's own short handoff cue if speaker reverb leaked into the start."""
    if not from_voice:
        return text
    cleaned = _LEADING_CUE_RE.sub("", text, count=1).strip()
    return cleaned if cleaned else text


def _paste_preserving_clipboard(
    text: str,
    replace_all: bool = False,
    press_enter: bool = False,
    restore_clipboard: bool = True,
) -> bool:
    """Paste text into the active text box via Ctrl+V while preserving the clipboard."""
    user32 = ctypes.windll.user32
    vk_a = 0x41
    if not text and press_enter:
        user32.keybd_event(_VK_RETURN, 0, 0, 0)
        user32.keybd_event(_VK_RETURN, 0, _KEYEVENTF_KEYUP, 0)
        return False
    old_clip: str | None = None
    if restore_clipboard:
        try:
            old_clip = pyperclip.paste()
        except Exception:
            old_clip = None
    pyperclip.copy(text)
    time.sleep(0.04)
    if replace_all:
        user32.keybd_event(_VK_CONTROL, 0, 0, 0)
        user32.keybd_event(vk_a, 0, 0, 0)
        user32.keybd_event(vk_a, 0, _KEYEVENTF_KEYUP, 0)
        user32.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)
    user32.keybd_event(_VK_CONTROL, 0, 0, 0)
    user32.keybd_event(_VK_V, 0, 0, 0)
    user32.keybd_event(_VK_V, 0, _KEYEVENTF_KEYUP, 0)
    user32.keybd_event(_VK_CONTROL, 0, _KEYEVENTF_KEYUP, 0)
    if press_enter:
        time.sleep(0.05)
        user32.keybd_event(_VK_RETURN, 0, 0, 0)
        user32.keybd_event(_VK_RETURN, 0, _KEYEVENTF_KEYUP, 0)
    if restore_clipboard and old_clip is not None:
        time.sleep(0.10)
        try:
            pyperclip.copy(old_clip)
        except Exception:
            pass
    return bool(restore_clipboard and old_clip is not None)


class DictationEngine:
    """Fast verbatim dictation: Groq Whisper Turbo primary + Gemini Flash fallback."""

    def __init__(
        self,
        on_state: Callable[[str, str], None],
        on_level: Callable[[float], None],
        on_done_chime: Callable[[], None],
        stop_live_if_active: Callable[[], None] | None = None,
        on_return_to_live: Callable[[], None] | None = None,
        on_action_fx: Callable[[str], None] | None = None,
        on_mode_change: Callable[[bool], None] | None = None,
        on_hide_after_paste: Callable[[], None] | None = None,
        ducker: object | None = None,
    ) -> None:
        self._on_state = on_state
        self._on_level = on_level
        self._on_done_chime = on_done_chime
        self._stop_live_if_active = stop_live_if_active
        self._on_return_to_live = on_return_to_live
        self._on_action_fx = on_action_fx
        self._on_mode_change = on_mode_change
        self._on_hide_after_paste = on_hide_after_paste
        self._ducker = ducker
        self._return_to_live = False
        self._press_enter = False
        self._active = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        # Warm dictionary cache + Groq TLS connection quietly on startup.
        threading.Thread(target=self._warmup, daemon=True, name="aaki-dictate-warm").start()

    @staticmethod
    def _warmup() -> None:
        _build_dictionary_hint()
        groq_key = get_groq_api_key()
        if groq_key:
            try:
                _get_groq_client().get(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {groq_key}"},
                )
            except Exception:
                pass

    @property
    def active(self) -> bool:
        return self._active

    def toggle(self) -> None:
        if self._active:
            self._stop_event.set()
            return
        self.start()

    def start(self, return_to_live: bool = False, press_enter: bool = False) -> None:
        if self._active:
            return
        if not get_groq_api_key() and not get_api_keys():
            self._on_state("error", "Missing GROQ_API_KEY / GEMINI_API_KEY in .env")
            return
        if self._stop_live_if_active:
            self._stop_live_if_active()
        self._return_to_live = bool(return_to_live)
        self._press_enter = bool(press_enter)
        self._stop_event.clear()
        self._active = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="aaki-dictation")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _transcribe_groq(self, audio_bytes: bytes, filename: str, mime: str, vocab: str) -> str:
        groq_key = get_groq_api_key()
        if not groq_key:
            return ""
        t0 = time.monotonic()
        client = _get_groq_client()
        data = {
            "model": _GROQ_MODEL,
            "response_format": "json",
            "temperature": "0",
        }
        if vocab:
            data["prompt"] = vocab
        resp = client.post(
            _GROQ_URL,
            headers={"Authorization": f"Bearer {groq_key}"},
            files={"file": (filename, audio_bytes, mime)},
            data=data,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text[:140]}")
        text = (resp.json().get("text") or "").strip()
        if text:
            log.info(
                "Dictation transcribed with %s (Groq, %s, %.0f KB, %d chars, %.2fs).",
                _GROQ_MODEL,
                filename.rsplit(".", 1)[-1],
                len(audio_bytes) / 1024.0,
                len(text),
                time.monotonic() - t0,
            )
        return text

    def _transcribe_gemini(
        self, audio_bytes: bytes, mime: str, app_title: str, app_mode: str, vocab: str
    ) -> str:
        audio_part = types.Part.from_bytes(data=audio_bytes, mime_type=mime)
        prompt = _build_gemini_prompt(app_title, app_mode, vocab)
        gen_cfg = types.GenerateContentConfig(
            temperature=0.0,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
        last_err: Exception | None = None
        for model in _MODELS:
            for idx0, key in key_pool.ordered_keys(model):
                idx = idx0 + 1
                try:
                    client = _get_gemini_client(key)
                    t0 = time.monotonic()
                    resp = client.models.generate_content(
                        model=model,
                        contents=[prompt, audio_part],
                        config=gen_cfg,
                    )
                    text = (getattr(resp, "text", None) or "").strip()
                    if text:
                        key_pool.mark_healthy(key, model)
                        log.info(
                            "Dictation transcribed with %s (key #%d, %d chars, %.2fs).",
                            model,
                            idx,
                            len(text),
                            time.monotonic() - t0,
                        )
                        return text
                except Exception as exc:
                    last_err = exc
                    msg = str(exc).replace("\n", " ")
                    low = msg.lower()
                    if "404" in msg or "not_found" in low or "no longer available" in low:
                        key_pool.mark_cooldown(key, model, 86400.0)
                    elif "429" in msg or "quota" in low or "resource_exhausted" in low:
                        key_pool.mark_cooldown(key, model, 7200.0)
                    log.warning("Dictation %s key #%d failed: %s", model, idx, msg[:120])
                    continue
        if last_err:
            raise last_err
        return ""

    def _apply_self_correction_groq(self, text: str) -> str:
        """Resolve unambiguous mid-sentence corrections via fast Groq 8B LLM (1.5s timeout)."""
        if not text or not _SELF_CORRECTION_RE.search(text):
            return text
        groq_key = get_groq_api_key()
        if not groq_key:
            return text
        t0 = time.monotonic()
        try:
            resp = _get_groq_client().post(
                _GROQ_CHAT_URL,
                headers={"Authorization": f"Bearer {groq_key}"},
                json={
                    "model": _GROQ_FIX_MODEL,
                    "temperature": 0,
                    "max_tokens": min(256, max(48, len(text) + 32)),
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You clean up dictated text ONLY by applying explicit self-corrections "
                                "(e.g. 'meet at 5, no wait, make that 6' -> 'meet at 6', "
                                "'say hi, scratch that, say hello' -> 'say hello'). "
                                "Keep every other word, casing, slang, and Hinglish verbatim. "
                                "Output ONLY the final cleaned text with no quotes or explanation."
                            ),
                        },
                        {"role": "user", "content": text},
                    ],
                },
                timeout=1.5,
            )
            if resp.status_code != 200:
                return text
            choices = resp.json().get("choices") or []
            fixed = ((choices[0].get("message") or {}).get("content") or "").strip().strip('"')
            if fixed and len(fixed) <= len(text) + 40:
                log.info(
                    "Self-correction applied (%s, %.2fs): %d -> %d chars.",
                    _GROQ_FIX_MODEL,
                    time.monotonic() - t0,
                    len(text),
                    len(fixed),
                )
                return fixed
        except Exception as exc:
            log.warning("Self-correction skipped (%s); keeping raw transcript.", exc)
        return text

    def _transcribe(
        self, audio_bytes: bytes, filename: str, mime: str, app_title: str, app_mode: str
    ) -> str:
        vocab = _build_dictionary_hint()
        if get_groq_api_key():
            try:
                text = self._transcribe_groq(audio_bytes, filename, mime, vocab)
                if text:
                    return self._apply_self_correction_groq(text)
            except Exception as exc:
                log.warning("Groq dictation failed; falling back to Gemini Flash: %s", exc)
        return self._transcribe_gemini(audio_bytes, mime, app_title, app_mode, vocab)

    def _finish_exit(self, should_return: bool, delay_s: float = 0.0) -> None:
        """Reset all dictation flags consistently and either return to Live or auto-hide."""
        self._return_to_live = False
        self._press_enter = False
        self._active = False
        if delay_s > 0:
            time.sleep(delay_s)
        if self._on_mode_change:
            self._on_mode_change(False)
        if should_return and self._on_return_to_live:
            time.sleep(0.12)
            self._on_return_to_live()
        elif not should_return and self._on_hide_after_paste:
            self._on_hide_after_paste()

    def _run(self) -> None:
        chunks: list[np.ndarray] = []
        heard_speech = False
        peak_rms = 0.0
        stop_reason = "manual"
        last_speech_at = time.monotonic()
        started_at = last_speech_at

        self._on_state("listening", "Dictating… (tap orb or release keys to finish)")
        if self._on_mode_change:
            self._on_mode_change(True)
        if self._on_action_fx:
            self._on_action_fx("dictate_start")
        if self._ducker is not None:
            self._ducker.acquire()
        user32 = ctypes.windll.user32
        vk_space = 0x20
        space_held_at_start = bool(user32.GetAsyncKeyState(vk_space) & 0x8000)
        hold_to_talk = False
        try:
            with sd.InputStream(
                samplerate=_SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=_CHUNK_FRAMES,
            ) as stream:
                while not self._stop_event.is_set():
                    data, _ = stream.read(_CHUNK_FRAMES)
                    arr = np.asarray(data, dtype=np.int16).reshape(-1)
                    chunks.append(arr.copy())

                    rms = float(np.sqrt(np.mean((arr.astype(np.float32) / 32768.0) ** 2)))
                    if rms > peak_rms:
                        peak_rms = rms
                    self._on_level(min(1.0, rms * 10.0))

                    now = time.monotonic()
                    elapsed = now - started_at

                    # Smart Hold-to-Talk: holding Space >= 0.45s enters hold mode; releasing
                    # stops recording immediately with 0 ms silence wait. Quick taps still toggle!
                    if space_held_at_start:
                        is_down = bool(user32.GetAsyncKeyState(vk_space) & 0x8000)
                        if is_down and elapsed >= 0.45:
                            hold_to_talk = True
                        elif hold_to_talk and not is_down:
                            stop_reason = "key_release"
                            break
                        elif not is_down and elapsed < 0.45:
                            space_held_at_start = False

                    if rms >= _SPEECH_RMS_THRESHOLD:
                        heard_speech = True
                        last_speech_at = now
                    elif heard_speech and (now - last_speech_at) >= _SILENCE_STOP_S:
                        stop_reason = "silence"
                        break
                    elif not heard_speech and elapsed >= _INITIAL_WAIT_S:
                        stop_reason = "no_speech"
                        break
                    if elapsed >= _MAX_SECONDS:
                        stop_reason = "max_time"
                        break
        except Exception as exc:
            log.exception("Dictation recording error: %s", exc)
            self._on_level(0.0)
            self._on_state("error", "Mic recording error")
            self._finish_exit(should_return=self._return_to_live, delay_s=0.0)
            return
        finally:
            if self._ducker is not None:
                self._ducker.release()
        log.info(
            "Dictation stopped (reason=%s, dur=%.1fs, peak_rms=%.4f, heard=%s)",
            stop_reason,
            time.monotonic() - started_at,
            peak_rms,
            heard_speech,
        )

        self._on_level(0.0)
        if not chunks or not heard_speech:
            self._on_state("idle", "No speech detected")
            self._finish_exit(should_return=self._return_to_live, delay_s=0.18 if not self._return_to_live else 0.0)
            return

        pcm = np.concatenate(chunks)
        if pcm.size < int(_SAMPLE_RATE * 0.25):
            self._on_state("idle", "Dictation too short")
            self._finish_exit(should_return=self._return_to_live, delay_s=0.18 if not self._return_to_live else 0.0)
            return

        app_title, app_mode = _get_active_app_mode()
        self._on_state("thinking", "Transcribing…")
        try:
            audio_bytes, filename, mime = _encode_audio(pcm, _SAMPLE_RATE)
            text = self._transcribe(audio_bytes, filename, mime, app_title, app_mode)
        except Exception as exc:
            log.exception("Dictation transcription failed: %s", exc)
            msg = (
                key_pool.quota_exhausted_message(_MODELS[0])
                if key_pool.is_quota_error(exc)
                else "Transcription failed"
            )
            self._on_state("error", msg)
            self._finish_exit(should_return=self._return_to_live, delay_s=0.0)
            return

        if not text:
            self._on_state("idle", "Nothing transcribed")
            self._finish_exit(should_return=self._return_to_live, delay_s=0.18 if not self._return_to_live else 0.0)
            return

        text = _strip_leaked_cue(text, from_voice=self._return_to_live)
        text = _apply_chat_polish(text, app_mode)
        text, auto_send = _split_send_command(text)
        should_send = self._press_enter or auto_send
        _paste_preserving_clipboard(text, press_enter=should_send)
        self._on_done_chime()
        if self._on_action_fx:
            self._on_action_fx("paste")
        status = f"Sent ({len(text)} chars)" if should_send else f"Pasted ({len(text)} chars)"
        self._on_state("idle", status)

        should_return = self._return_to_live
        self._finish_exit(should_return=should_return, delay_s=0.22 if not should_return else 0.55)
