"""Hybrid ultra-fast dictation: instant live Vosk word-by-word -> Gemini Flash polish.

Flow (Option C):
  1. Streams 16 kHz / 40 ms audio into a cached local Vosk model (0 tokens, <10 ms).
  2. Types words live into the focused text box via batched Win32 SendInput
     (diff-only updates, zero clipboard thrashing, locked to the starting window).
  3. On silence/stop, runs one fast `gemini-2.5-flash` pass (`thinking_budget=0`,
     reused HTTP client pool) to replace only the live chars with clean punctuated text.
  4. If Gemini is offline or rate-limited, keeps the live Vosk draft intact!
"""

from __future__ import annotations

import ctypes
import io
import json
import logging
import re
import threading
import time
import wave
from typing import Callable

import numpy as np
import pyperclip
import sounddevice as sd
from google import genai
from google.genai import types

from aaki import key_pool
from aaki.config import ROOT_DIR, get_api_keys

log = logging.getLogger("aaki.dictation")

_SAMPLE_RATE = 16000
_CHUNK_FRAMES = 640  # 40 ms blocks for snappy word-for-word live updates
_MAX_SECONDS = 45.0
_SILENCE_STOP_S = 1.65
_INITIAL_WAIT_S = 6.0
_SPEECH_RMS_THRESHOLD = 0.008
_LIVE_UPDATE_INTERVAL_S = 0.075
_MODELS = ("gemini-2.5-flash",)

_VOSK_MODEL_DIR = ROOT_DIR / ".models" / "vosk-model-small-en-us-0.15"
_vosk_model = None
_vosk_lock = threading.Lock()
_vosk_failed = False

_client_cache: dict[str, genai.Client] = {}
_client_lock = threading.Lock()

_TRANSCRIBE_PROMPT = (
    "Transcribe this audio cleanly and naturally with accurate punctuation and capitalization. "
    "Remove obvious filler stutters (like 'um', 'uh') while keeping the speaker's exact wording. "
    "Output ONLY the transcribed text — no quotes, no commentary, no markdown."
)

_SEND_SUFFIX_RE = re.compile(
    r"[\s,.;:!?-]*(?:and\s+)?(?:send\s+it|hit\s+enter|press\s+enter|submit\s+it|send\s+that|hit\s+send|send)\s*[.!?]*$",
    re.IGNORECASE,
)

_LEADING_CUE_RE = re.compile(
    r"^\s*(?:go\s+ahead|got\s+it|let'?s\s+go|sure|okay|ok|alright|ready|all\s+right)[.,!?\s—-]+",
    re.IGNORECASE,
)

_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_INPUT_KEYBOARD = 1
_VK_BACK = 0x08
_VK_CONTROL = 0x11
_VK_V = 0x56
_VK_RETURN = 0x0D


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_UNION)]


def _send_key_events(events: list[_INPUT]) -> None:
    if not events:
        return
    arr = (_INPUT * len(events))(*events)
    ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))


def _send_backspaces(count: int) -> None:
    if count <= 0:
        return
    extra = ctypes.pointer(ctypes.c_ulong(0))
    events: list[_INPUT] = []
    for _ in range(count):
        ev_down = _INPUT(type=_INPUT_KEYBOARD)
        ev_down.u.ki = _KEYBDINPUT(wVk=_VK_BACK, wScan=0, dwFlags=0, time=0, dwExtraInfo=extra)
        ev_up = _INPUT(type=_INPUT_KEYBOARD)
        ev_up.u.ki = _KEYBDINPUT(wVk=_VK_BACK, wScan=0, dwFlags=_KEYEVENTF_KEYUP, time=0, dwExtraInfo=extra)
        events.append(ev_down)
        events.append(ev_up)
    _send_key_events(events)


def _send_unicode(text: str) -> None:
    if not text:
        return
    extra = ctypes.pointer(ctypes.c_ulong(0))
    events: list[_INPUT] = []
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            continue
        ev_down = _INPUT(type=_INPUT_KEYBOARD)
        ev_down.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=extra)
        ev_up = _INPUT(type=_INPUT_KEYBOARD)
        ev_up.u.ki = _KEYBDINPUT(
            wVk=0, wScan=code, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=extra
        )
        events.append(ev_down)
        events.append(ev_up)
    _send_key_events(events)


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return i


def _get_vosk_model():
    """Load and cache the local Vosk model once for instant (~5 ms) live dictation startup."""
    global _vosk_model, _vosk_failed
    if _vosk_model is not None or _vosk_failed:
        return _vosk_model
    with _vosk_lock:
        if _vosk_model is not None or _vosk_failed:
            return _vosk_model
        if not (_VOSK_MODEL_DIR.exists() and any(_VOSK_MODEL_DIR.iterdir())):
            _vosk_failed = True
            return None
        try:
            from vosk import Model, SetLogLevel

            SetLogLevel(-1)
            _vosk_model = Model(str(_VOSK_MODEL_DIR))
            log.info("Cached Vosk model for live hybrid dictation.")
        except Exception as exc:
            _vosk_failed = True
            log.warning("Vosk live preview unavailable (%s); falling back to Gemini-only.", exc)
        return _vosk_model


def _get_client(api_key: str) -> genai.Client:
    """Reuse genai.Client instances to keep TLS connections warm across dictations."""
    with _client_lock:
        cli = _client_cache.get(api_key)
        if cli is None:
            cli = genai.Client(api_key=api_key)
            _client_cache[api_key] = cli
        return cli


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
    """Hybrid live Vosk word-by-word dictation polished by fast Gemini Flash."""

    def __init__(
        self,
        on_state: Callable[[str, str], None],
        on_level: Callable[[float], None],
        on_done_chime: Callable[[], None],
        stop_live_if_active: Callable[[], None] | None = None,
        on_return_to_live: Callable[[], None] | None = None,
        on_action_fx: Callable[[str], None] | None = None,
        ducker: object | None = None,
    ) -> None:
        self._on_state = on_state
        self._on_level = on_level
        self._on_done_chime = on_done_chime
        self._stop_live_if_active = stop_live_if_active
        self._on_return_to_live = on_return_to_live
        self._on_action_fx = on_action_fx
        self._ducker = ducker
        self._return_to_live = False
        self._press_enter = False
        self._active = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        # Pre-warm Vosk on a quiet background thread so even the first dictation is instant.
        threading.Thread(target=_get_vosk_model, daemon=True, name="aaki-vosk-warm").start()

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
        if not get_api_keys():
            self._on_state("error", "Missing GEMINI_API_KEY in .env")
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

    def _transcribe(self, wav_bytes: bytes) -> str:
        audio_part = types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")
        last_err: Exception | None = None
        gen_cfg = types.GenerateContentConfig(
            temperature=0.0,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
        for model in _MODELS:
            for idx0, key in key_pool.ordered_keys(model):
                idx = idx0 + 1
                try:
                    client = _get_client(key)
                    t0 = time.monotonic()
                    resp = client.models.generate_content(
                        model=model,
                        contents=[_TRANSCRIBE_PROMPT, audio_part],
                        config=gen_cfg,
                    )
                    text = (getattr(resp, "text", None) or "").strip()
                    if text:
                        key_pool.mark_healthy(key, model)
                        log.info(
                            "Dictation polished with %s (key #%d, %d chars, %.2fs).",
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

    def _sync_live_text(self, target_hwnd: int, prev: str, desired: str) -> str:
        """Apply minimal diff-only backspaces + Unicode chars if the original window is still focused."""
        if desired == prev:
            return prev
        try:
            if ctypes.windll.user32.GetForegroundWindow() != target_hwnd:
                return prev
        except Exception:
            return prev
        cp = _common_prefix_len(prev, desired)
        erase = len(prev) - cp
        add = desired[cp:]
        if erase > 0:
            _send_backspaces(erase)
        if add:
            _send_unicode(add)
        return desired

    def _run(self) -> None:
        chunks: list[np.ndarray] = []
        heard_speech = False
        peak_rms = 0.0
        stop_reason = "manual"
        last_speech_at = time.monotonic()
        started_at = last_speech_at

        user32 = ctypes.windll.user32
        target_hwnd = int(user32.GetForegroundWindow() or 0)
        vosk_model = _get_vosk_model()
        rec = None
        if vosk_model is not None:
            try:
                from vosk import KaldiRecognizer

                rec = KaldiRecognizer(vosk_model, _SAMPLE_RATE)
            except Exception:
                rec = None

        committed_parts: list[str] = []
        typed_live = ""
        last_live_push = 0.0

        self._on_state("listening", "Dictating live… (tap to finish)")
        if self._on_action_fx:
            self._on_action_fx("dictate_start")
        if self._ducker is not None:
            self._ducker.acquire()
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
                    if rms >= _SPEECH_RMS_THRESHOLD:
                        heard_speech = True
                        last_speech_at = now

                    # Live word-for-word Vosk streaming (zero API quota!)
                    if rec is not None and target_hwnd:
                        if rec.AcceptWaveform(arr.tobytes()):
                            fin = json.loads(rec.Result()).get("text", "").strip()
                            if fin:
                                committed_parts.append(fin)
                        if (now - last_live_push) >= _LIVE_UPDATE_INTERVAL_S:
                            partial = json.loads(rec.PartialResult()).get("partial", "").strip()
                            full_live = " ".join(p for p in (*committed_parts, partial) if p)
                            if full_live:
                                full_live = _strip_leaked_cue(full_live, from_voice=self._return_to_live)
                                typed_live = self._sync_live_text(target_hwnd, typed_live, full_live)
                            last_live_push = now

                    if heard_speech and (now - last_speech_at) >= _SILENCE_STOP_S:
                        stop_reason = "silence"
                        break
                    if not heard_speech and (now - started_at) >= _INITIAL_WAIT_S:
                        stop_reason = "no_speech"
                        break
                    if (now - started_at) >= _MAX_SECONDS:
                        stop_reason = "max_time"
                        break
        except Exception as exc:
            log.exception("Dictation recording error: %s", exc)
            self._on_level(0.0)
            self._on_state("error", "Mic recording error")
            self._active = False
            return
        finally:
            if self._ducker is not None:
                self._ducker.release()

        # Flush any final buffered Vosk words before polishing.
        if rec is not None:
            try:
                tail = json.loads(rec.FinalResult()).get("text", "").strip()
                if tail:
                    committed_parts.append(tail)
            except Exception:
                pass

        log.info(
            "Dictation stopped (reason=%s, dur=%.1fs, peak_rms=%.4f, heard=%s, live_chars=%d)",
            stop_reason,
            time.monotonic() - started_at,
            peak_rms,
            heard_speech,
            len(typed_live),
        )

        self._on_level(0.0)
        if not chunks or not heard_speech:
            self._on_state("idle", "No speech detected")
            should_return = self._return_to_live
            self._return_to_live = False
            self._active = False
            if should_return and self._on_return_to_live:
                self._on_return_to_live()
            return

        pcm = np.concatenate(chunks)
        if pcm.size < int(_SAMPLE_RATE * 0.25):
            self._on_state("idle", "Dictation too short")
            should_return = self._return_to_live
            self._return_to_live = False
            self._active = False
            if should_return and self._on_return_to_live:
                self._on_return_to_live()
            return

        self._on_state("thinking", "Polishing…")
        polished = ""
        polish_err: Exception | None = None
        try:
            wav_bytes = _pcm_to_wav_bytes(pcm, _SAMPLE_RATE)
            polished = self._transcribe(wav_bytes)
        except Exception as exc:
            polish_err = exc
            log.warning("Dictation polish failed (keeping live draft if any): %s", exc)

        if not polished:
            if typed_live:
                # Keep the live Vosk draft already typed so user never loses words!
                clean_live, auto_send = _split_send_command(typed_live)
                if clean_live != typed_live and target_hwnd and user32.GetForegroundWindow() == target_hwnd:
                    typed_live = self._sync_live_text(target_hwnd, typed_live, clean_live)
                if self._press_enter or auto_send:
                    _paste_preserving_clipboard("", press_enter=True, restore_clipboard=False)
                self._on_done_chime()
                msg = (
                    key_pool.quota_exhausted_message(_MODELS[0])
                    if polish_err and key_pool.is_quota_error(polish_err)
                    else f"Kept live draft ({len(typed_live)} chars)"
                )
                self._on_state("idle", msg)
            else:
                msg = (
                    key_pool.quota_exhausted_message(_MODELS[0])
                    if polish_err and key_pool.is_quota_error(polish_err)
                    else ("Nothing transcribed" if polish_err is None else "Transcription failed")
                )
                self._on_state("error" if polish_err else "idle", msg)
            should_return = self._return_to_live
            self._return_to_live = False
            self._press_enter = False
            self._active = False
            if should_return and self._on_return_to_live:
                self._on_return_to_live()
            return

        polished = _strip_leaked_cue(polished, from_voice=self._return_to_live)
        polished, auto_send = _split_send_command(polished)
        should_send = self._press_enter or auto_send

        # Swap out ONLY the live preview chars we typed, then paste the polished text.
        if typed_live and target_hwnd and user32.GetForegroundWindow() == target_hwnd:
            _send_backspaces(len(typed_live))
            time.sleep(0.02)

        _paste_preserving_clipboard(polished, press_enter=should_send)
        self._on_done_chime()
        if self._on_action_fx:
            self._on_action_fx("paste")
        status = f"Sent ({len(polished)} chars)" if should_send else f"Pasted ({len(polished)} chars)"
        self._on_state("idle", status)

        should_return = self._return_to_live
        self._return_to_live = False
        self._press_enter = False
        self._active = False
        if should_return and self._on_return_to_live:
            time.sleep(0.62)  # let the pearl-silver paste flash breathe cleanly before connecting
            self._on_return_to_live()
