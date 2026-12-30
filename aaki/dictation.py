"""Fast, high-accuracy verbatim dictation via Gemini Flash (`thinking_budget=0`).

Keeps zero live-typing flicker and zero backspace races:
  - Records 16 kHz / 40 ms audio locally with auto-silence stop.
  - Uses a warm cached `genai.Client` pool + `thinking_budget=0` on
    `gemini-2.5-flash` for crisp punctuation and fast (~2s) turnaround.
  - Pastes cleanly while preserving the clipboard, plays the chime, and
    returns to live chat when started by voice.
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

import numpy as np
import pyperclip
import sounddevice as sd
from google import genai
from google.genai import types

from aaki import key_pool
from aaki.config import get_api_keys

log = logging.getLogger("aaki.dictation")

_SAMPLE_RATE = 16000
_CHUNK_FRAMES = 640  # 40 ms
_MAX_SECONDS = 45.0
_SILENCE_STOP_S = 1.65
_INITIAL_WAIT_S = 6.0
_SPEECH_RMS_THRESHOLD = 0.008
_MODELS = ("gemini-2.5-flash",)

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
_VK_CONTROL = 0x11
_VK_V = 0x56
_VK_RETURN = 0x0D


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
    """Fast verbatim dictation backed by warmed Gemini Flash (`thinking_budget=0`)."""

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

    def _run(self) -> None:
        chunks: list[np.ndarray] = []
        heard_speech = False
        peak_rms = 0.0
        stop_reason = "manual"
        last_speech_at = time.monotonic()
        started_at = last_speech_at

        self._on_state("listening", "Dictating… (tap orb or Ctrl+Alt+Space to finish)")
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
                    elif heard_speech and (now - last_speech_at) >= _SILENCE_STOP_S:
                        stop_reason = "silence"
                        break
                    elif not heard_speech and (now - started_at) >= _INITIAL_WAIT_S:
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

        self._on_state("thinking", "Transcribing…")
        try:
            wav_bytes = _pcm_to_wav_bytes(pcm, _SAMPLE_RATE)
            text = self._transcribe(wav_bytes)
        except Exception as exc:
            log.exception("Dictation transcription failed: %s", exc)
            msg = (
                key_pool.quota_exhausted_message(_MODELS[0])
                if key_pool.is_quota_error(exc)
                else "Transcription failed"
            )
            self._on_state("error", msg)
            self._active = False
            return

        if not text:
            self._on_state("idle", "Nothing transcribed")
            self._active = False
            return

        text = _strip_leaked_cue(text, from_voice=self._return_to_live)
        text, auto_send = _split_send_command(text)
        should_send = self._press_enter or auto_send
        _paste_preserving_clipboard(text, press_enter=should_send)
        self._on_done_chime()
        if self._on_action_fx:
            self._on_action_fx("paste")
        status = f"Sent ({len(text)} chars)" if should_send else f"Pasted ({len(text)} chars)"
        self._on_state("idle", status)

        should_return = self._return_to_live
        self._return_to_live = False
        self._press_enter = False
        self._active = False
        if should_return and self._on_return_to_live:
            time.sleep(0.62)  # let the pearl-silver paste flash breathe cleanly before connecting
            self._on_return_to_live()
