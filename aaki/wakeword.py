"""Ultra-lightweight offline wake-word listener for AAKI using Vosk grammar mode.

Uses a strict RMS energy gate so the speech engine stays idle during silence (<1% CPU).
Automatically pauses while an active Gemini Live session is running.
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

from aaki.config import ROOT_DIR

log = logging.getLogger("aaki.wake")

_MODEL_NAME = "vosk-model-small-en-us-0.15"
_MODEL_URL = f"https://alphacephei.com/vosk/models/{_MODEL_NAME}.zip"
_MODELS_DIR = ROOT_DIR / ".models"
_MODEL_DIR = _MODELS_DIR / _MODEL_NAME


def _ensure_model() -> Path | None:
    if _MODEL_DIR.exists() and any(_MODEL_DIR.iterdir()):
        return _MODEL_DIR
    try:
        _MODELS_DIR.mkdir(parents=True, exist_ok=True)
        zip_path = _MODELS_DIR / f"{_MODEL_NAME}.zip"
        log.info("Downloading Vosk wake-word model (~40 MB)...")
        urllib.request.urlretrieve(_MODEL_URL, zip_path)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(_MODELS_DIR)
        zip_path.unlink(missing_ok=True)
        if _MODEL_DIR.exists():
            log.info("Vosk wake-word model ready.")
            return _MODEL_DIR
    except Exception as exc:
        log.warning("Failed to download Vosk model: %s", exc)
        if _MODELS_DIR.exists() and not _MODEL_DIR.exists():
            shutil.rmtree(_MODELS_DIR / _MODEL_NAME, ignore_errors=True)
    return None


class WakeWordListener:
    """Energy-gated offline Vosk listener for custom wake words (default: 'AAKI')."""

    def __init__(
        self,
        aliases: list[str],
        on_wake: Callable[[], None],
        is_paused: Callable[[], bool],
        sample_rate: int = 16000,
    ) -> None:
        self._aliases = [a.strip().lower() for a in aliases if a.strip()] or ["aaki", "aki"]
        self._on_wake = on_wake
        self._is_paused = is_paused
        self._sample_rate = sample_rate

        self._enabled = True
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cooldown_until = 0.0

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        self._enabled = bool(value)
        if self._enabled and (not self._thread or not self._thread.is_alive()):
            self.start()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="aaki-wake")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _matches(self, text: str) -> bool:
        t = text.strip().lower()
        if not t:
            return False
        # Strip [unk] noise tokens so random speech ending in 'oki' doesn't false-trigger
        tokens = [w for w in t.split() if w != "[unk]"]
        if not tokens:
            return False
        cleaned = " ".join(tokens)
        if "[unk]" in t and len(tokens) == 1 and tokens[0] in ("oki", "ah"):
            return False
        words = set(tokens)
        for alias in self._aliases:
            if " " in alias:
                if alias in cleaned:
                    return True
            elif alias in words:
                return True
        return False

    def _run(self) -> None:
        model_path = _ensure_model()
        if not model_path or self._stop.is_set():
            return
        try:
            from vosk import KaldiRecognizer, Model, SetLogLevel, _c

            SetLogLevel(-1)
            model = Model(str(model_path))
            # Filter out-of-vocabulary tokens so Vosk never silently ignores aliases.
            valid_aliases = []
            for alias in self._aliases:
                words = alias.split()
                if all(_c.vosk_model_find_word(model._handle, w.encode("utf-8")) != -1 for w in words):
                    valid_aliases.append(alias)
                else:
                    log.info("Skipping OOV wake alias: %r", alias)
            self._aliases = valid_aliases or ["aki"]
            grammar = json.dumps(self._aliases + ["[unk]"])
            rec = KaldiRecognizer(model, self._sample_rate, grammar)
        except Exception as exc:
            log.warning("Vosk initialization failed: %s", exc)
            return

        log.info("Wake-word listener ready for: %s", ", ".join(self._aliases))
        block = int(self._sample_rate * 0.1)  # 100 ms chunks = fewer wakeups = lower battery
        rms_threshold = 240.0  # int16 RMS gate tuned for quiet laptop mic arrays
        hang_until = 0.0
        speech_streak = 0

        while not self._stop.is_set():
            if not self._enabled or self._is_paused():
                time.sleep(0.25)
                continue

            try:
                with sd.InputStream(
                    samplerate=self._sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=block,
                ) as stream:
                    while not self._stop.is_set() and self._enabled and not self._is_paused():
                        data, _ = stream.read(block)
                        now = time.monotonic()
                        if now < self._cooldown_until:
                            continue
                        arr = data[:, 0].astype(np.float32)
                        if not arr.size:
                            continue
                        rms = float(np.sqrt(np.mean(arr * arr)))
                        peak = float(np.max(np.abs(arr)))
                        crest = peak / (rms + 1e-6)
                        # Reject sharp keyboard key-click transients (high crest factor)
                        if rms >= rms_threshold and crest < 7.5:
                            speech_streak += 1
                            if speech_streak >= 2:  # >=200 ms sustained voice before running Vosk
                                hang_until = now + 0.9
                        else:
                            speech_streak = 0
                        if now > hang_until:
                            continue
                        pcm = data.tobytes()
                        if rec.AcceptWaveform(pcm):
                            res = json.loads(rec.Result())
                            if self._matches(res.get("text", "")):
                                self._cooldown_until = now + 2.5
                                log.info("Wake word detected: %r", res.get("text"))
                                self._on_wake()
                        else:
                            partial = json.loads(rec.PartialResult())
                            if self._matches(partial.get("partial", "")):
                                rec.Reset()
                                self._cooldown_until = now + 2.5
                                log.info("Wake word detected (partial): %r", partial.get("partial"))
                                self._on_wake()
            except Exception as exc:
                log.warning("Wake-word stream error: %s", exc)
                time.sleep(1.0)
