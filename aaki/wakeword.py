"""Ultra-lightweight offline wake-word listener for AAKI using Vosk grammar mode.

Uses a strict RMS energy gate so the speech engine stays idle during silence (<1% CPU).
Automatically pauses while an active Gemini Live session is running.
"""

from __future__ import annotations

import ctypes
import json
import logging
import shutil
import sys
import threading
import time
import urllib.request
import zipfile
from ctypes import POINTER, byref, c_float, c_void_p, cast, wintypes
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

from aaki.audio_duck import _CLSID_MMDeviceEnumerator, _GUID, _IID_IMMDeviceEnumerator, _g, _release
from aaki.config import ROOT_DIR

log = logging.getLogger("aaki.wake")

_MODEL_NAME = "vosk-model-small-en-us-0.15"
_MODEL_URL = f"https://alphacephei.com/vosk/models/{_MODEL_NAME}.zip"
_MODELS_DIR = ROOT_DIR / ".models"
_MODEL_DIR = _MODELS_DIR / _MODEL_NAME
_MEL_ONNX = _MODELS_DIR / "melspectrogram.onnx"
_EMB_ONNX = _MODELS_DIR / "embedding_model.onnx"
_WAKE_ONNX = _MODELS_DIR / "aaki.onnx"
_SHERPA_DIR = _MODELS_DIR / "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"


class _SherpaWakeDetector:
    """Zero-training streaming keyword spotter powered by sherpa-onnx (GigaSpeech 3.3M int8)."""

    def __init__(self, model_dir: Path = _SHERPA_DIR) -> None:
        import sherpa_onnx

        kw_path = model_dir / "aaki_keywords.txt"
        tokens_path = model_dir / "tokens.txt"
        enc_path = model_dir / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        dec_path = model_dir / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        joi_path = model_dir / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        for p in (kw_path, tokens_path, enc_path, dec_path, joi_path):
            if not p.exists():
                raise FileNotFoundError(f"Missing sherpa-onnx KWS file: {p}")

        self._kws = sherpa_onnx.KeywordSpotter(
            tokens=str(tokens_path),
            encoder=str(enc_path),
            decoder=str(dec_path),
            joiner=str(joi_path),
            num_threads=1,
            max_active_paths=4,
            keywords_file=str(kw_path),
            keywords_score=2.0,
            keywords_threshold=0.15,
            num_trailing_blanks=1,
            provider="cpu",
        )
        self._stream = self._kws.create_stream()
        self._preroll: list[np.ndarray] = []  # up to ~0.5 s pre-roll (5 x 100 ms chunks)
        self._awake_until = 0.0
        # Stateful 80 Hz first-order high-pass filter (strips fan hum / desk rumble)
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0

    def reset(self) -> None:
        self._kws.reset_stream(self._stream)
        self._preroll.clear()
        self._awake_until = 0.0
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0

    def _preprocess(self, arr_f32: np.ndarray) -> np.ndarray:
        """Apply lightweight 80 Hz high-pass filter + gentle AGC for soft/distant calls."""
        x = arr_f32 / 32768.0
        # First-order RC high-pass: alpha = exp(-2*pi*80/16000) ~= 0.969
        alpha = 0.969
        y = np.empty_like(x)
        px = self._hp_prev_x
        py = self._hp_prev_y
        for i in range(x.size):
            xi = float(x[i])
            yi = alpha * (py + xi - px)
            y[i] = yi
            px = xi
            py = yi
        self._hp_prev_x = px
        self._hp_prev_y = py
        # Gentle AGC: lift soft conversational speech toward ~0.06 RMS (capped at 4x gain)
        rms = float(np.sqrt(np.mean(y * y)))
        if rms > 0.0025:
            gain = min(4.0, max(0.75, 0.06 / rms))
            y = np.clip(y * gain, -0.98, 0.98)
        return y

    def feed_int16(self, pcm: np.ndarray, sample_rate: int = 16000, allow_trigger: bool = True) -> str:
        """Feed mono int16 audio with HPF + gentle AGC + 0.5 s pre-roll gate."""
        if pcm is None or pcm.size == 0:
            return ""
        arr = pcm[:, 0].astype(np.float32) if pcm.ndim > 1 else pcm.astype(np.float32)
        rms = float(np.sqrt(np.mean(arr * arr)))
        now = time.monotonic()
        if rms >= 95.0:
            self._awake_until = now + 1.8
        if now > self._awake_until:
            self._preroll.append(self._preprocess(arr))
            if len(self._preroll) > 5:
                del self._preroll[0]
            return ""
        if self._preroll:
            for pre in self._preroll:
                self._stream.accept_waveform(sample_rate, pre)
            self._preroll.clear()
        self._stream.accept_waveform(sample_rate, self._preprocess(arr))
        matched = ""
        while self._kws.is_ready(self._stream):
            self._kws.decode_stream(self._stream)
            res = self._kws.get_result(self._stream)
            if res:
                if allow_trigger:
                    matched = str(res).strip()
                self._kws.reset_stream(self._stream)
                self._preroll.clear()
        return matched


class _OnnxWakeDetector:
    """Zero-openwakeword-dependency ONNX runner for AAKI's custom aaki.onnx model.

    Exact openWakeWord v0.5.1 streaming pipeline:
      16 kHz int16 PCM (80 ms / 1280-sample steps, 480-sample context)
        -> melspectrogram.onnx (spec / 10 + 2)
        -> 76-frame rolling mel window -> embedding_model.onnx -> 96-dim vector
        -> 16-frame rolling embedding window -> aaki.onnx -> score in [0, 1]
    """

    def __init__(self, models_dir: Path = _MODELS_DIR) -> None:
        import onnxruntime as ort

        mel_path = models_dir / "melspectrogram.onnx"
        emb_path = models_dir / "embedding_model.onnx"
        wake_path = models_dir / "aaki.onnx"
        if not (mel_path.exists() and emb_path.exists() and wake_path.exists()):
            raise FileNotFoundError("Missing melspectrogram/embedding/aaki ONNX files in .models/")

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._mel = ort.InferenceSession(str(mel_path), opts, providers=["CPUExecutionProvider"])
        self._emb = ort.InferenceSession(str(emb_path), opts, providers=["CPUExecutionProvider"])
        self._wake = ort.InferenceSession(str(wake_path), opts, providers=["CPUExecutionProvider"])
        self._mel_in = self._mel.get_inputs()[0].name
        self._emb_in = self._emb.get_inputs()[0].name
        self._wake_in = self._wake.get_inputs()[0].name

        self._raw_ctx = np.zeros(480, dtype=np.float32)  # 3 * 160 overlap
        self._pending = np.zeros(0, dtype=np.float32)
        self._mel_buf = np.zeros((76, 32), dtype=np.float32)
        self._emb_buf = np.zeros((16, 96), dtype=np.float32)
        self._steps = 0

    def reset(self) -> None:
        self._raw_ctx.fill(0.0)
        self._pending = np.zeros(0, dtype=np.float32)
        self._mel_buf.fill(0.0)
        self._emb_buf.fill(0.0)
        self._steps = 0

    def feed_int16(self, pcm: np.ndarray) -> float:
        """Feed mono 16 kHz int16 samples; returns peak wake score across completed 80 ms steps."""
        if pcm is None or pcm.size == 0:
            return 0.0
        x = pcm[:, 0].astype(np.float32) if pcm.ndim > 1 else pcm.astype(np.float32)
        buf = np.concatenate((self._pending, x)) if self._pending.size else x
        best = 0.0
        pos = 0
        while buf.size - pos >= 1280:
            chunk = buf[pos : pos + 1280]
            pos += 1280
            inp = np.concatenate((self._raw_ctx, chunk))[None, :]
            self._raw_ctx = chunk[-480:].copy()
            spec = self._mel.run(None, {self._mel_in: inp})[0]
            spec = np.squeeze(spec)
            if spec.ndim == 1:
                spec = spec[None, :]
            spec = spec / 10.0 + 2.0
            n_m = spec.shape[0]
            if n_m >= 76:
                self._mel_buf[:] = spec[-76:]
            else:
                self._mel_buf[:-n_m] = self._mel_buf[n_m:]
                self._mel_buf[-n_m:] = spec
            emb = self._emb.run(None, {self._emb_in: self._mel_buf[None, :, :, None]})[0]
            emb_vec = np.squeeze(emb).astype(np.float32)
            self._emb_buf[:-1] = self._emb_buf[1:]
            self._emb_buf[-1] = emb_vec
            self._steps += 1
            if self._steps >= 16:
                score = float(self._wake.run(None, {self._wake_in: self._emb_buf[None, :, :]})[0].ravel()[0])
                if score > best:
                    best = score
        self._pending = buf[pos:].copy()
        return best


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


_IID_IAudioMeterInformation = _g("C02216F6-8C67-4B5B-9D00-D008E73E0064")


class _SpeakerPeakMeter:
    """Zero-dependency Win32 WASAPI reader for default speaker output peak (0.0..1.0)."""

    def __init__(self) -> None:
        self._meter = c_void_p()
        self._get_peak = None
        self._next_refresh = 0.0
        self._com_ready = False

    def _release_meter(self) -> None:
        _release(self._meter)
        self._meter = c_void_p()
        self._get_peak = None

    def _refresh(self) -> None:
        self._release_meter()
        if sys.platform != "win32":
            return
        try:
            ole32 = ctypes.windll.ole32
            if not self._com_ready:
                ole32.CoInitialize(None)
                self._com_ready = True
            enum_ptr = c_void_p()
            hr = ole32.CoCreateInstance(
                byref(_CLSID_MMDeviceEnumerator), None, 23, byref(_IID_IMMDeviceEnumerator), byref(enum_ptr)
            )
            if hr != 0 or not enum_ptr:
                return
            try:
                ev = cast(enum_ptr, POINTER(POINTER(c_void_p))).contents
                get_def = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, ctypes.c_int, ctypes.c_int, POINTER(c_void_p))(ev[4])
                dev_ptr = c_void_p()
                if get_def(enum_ptr, 0, 1, byref(dev_ptr)) != 0 or not dev_ptr:
                    return
                try:
                    dv = cast(dev_ptr, POINTER(POINTER(c_void_p))).contents
                    activate = ctypes.WINFUNCTYPE(
                        ctypes.c_long, c_void_p, POINTER(_GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p)
                    )(dv[3])
                    meter_ptr = c_void_p()
                    if activate(dev_ptr, byref(_IID_IAudioMeterInformation), 23, None, byref(meter_ptr)) == 0 and meter_ptr:
                        mv = cast(meter_ptr, POINTER(POINTER(c_void_p))).contents
                        self._meter = meter_ptr
                        self._get_peak = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, POINTER(c_float))(mv[3])
                finally:
                    rel_d = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(cast(dev_ptr, POINTER(POINTER(c_void_p))).contents[2])
                    rel_d(dev_ptr)
            finally:
                rel_e = ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(cast(enum_ptr, POINTER(POINTER(c_void_p))).contents[2])
                rel_e(enum_ptr)
        except Exception:
            self._release_meter()

    def peak(self) -> float:
        now = time.monotonic()
        if now >= self._next_refresh or self._get_peak is None:
            self._refresh()
            self._next_refresh = now + 4.0
        if self._get_peak is None or not self._meter:
            return 0.0
        val = c_float(0.0)
        if self._get_peak(self._meter, byref(val)) != 0:
            self._next_refresh = 0.0
            return 0.0
        return float(val.value)

    def close(self) -> None:
        self._release_meter()


_OFFLINE_COMMANDS: tuple[tuple[str, str], ...] = (
    ("volume up", "volume_up"),
    ("volume down", "volume_down"),
    ("mute", "mute"),
    ("unmute", "mute"),
    ("pause", "media_toggle"),
    ("play", "media_toggle"),
    ("next", "media_next"),
    ("skip", "media_next"),
    ("previous", "media_prev"),
    ("disappear", "hide"),
    ("hide", "hide"),
    ("dictate", "dictate"),
    ("dictation", "dictate"),
    ("dictation mode", "dictate"),
    ("start dictation", "dictate"),
    ("type it in", "dictate"),
    ("type it", "dictate"),
    ("type this", "dictate"),
    ("transcribe", "dictate"),
    ("write this down", "dictate"),
)


class WakeWordListener:
    """Energy-gated offline Vosk listener with zero-quota instant offline commands."""

    def __init__(
        self,
        aliases: list[str],
        on_wake: Callable[[], None],
        is_paused: Callable[[], bool],
        sample_rate: int = 16000,
        ignore_speaker_audio: bool = True,
        on_offline_command: Callable[[str], None] | None = None,
        onnx_enabled: bool = False,
        wake_engine: str = "sherpa",
    ) -> None:
        self._aliases = [a.strip().lower() for a in aliases if a.strip()] or ["aaki", "aki"]
        self._on_wake = on_wake
        self._on_offline_command = on_offline_command
        self._is_paused = is_paused
        self._sample_rate = sample_rate
        self._ignore_speaker_audio = bool(ignore_speaker_audio)
        self._onnx_enabled = bool(onnx_enabled)
        self._wake_engine = (wake_engine or "sherpa").strip().lower()
        self._cmd_phrases: dict[str, str] = {}

        self._enabled = True
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cooldown_until = 0.0
        self._ignore_spk_until = 0.0

    def ignore_speaker_for(self, seconds: float = 0.9) -> None:
        """Ignore brief self-playback chimes (e.g. dictation paste chime) so wake stays live."""
        self._ignore_spk_until = max(self._ignore_spk_until, time.monotonic() + float(seconds))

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

    def _matches(
        self,
        text: str,
        result_words: list[dict] | None = None,
        noisy_room: bool = False,
    ) -> tuple[bool, float]:
        t = text.strip().lower()
        if not t:
            return False, 0.0
        raw_tokens = t.split()
        unk_count = raw_tokens.count("[unk]")
        if unk_count > 1:
            return False, 0.0
        tokens = [w for w in raw_tokens if w != "[unk]"]
        if not tokens:
            return False, 0.0
        cleaned = " ".join(tokens)

        # Exact alias match only — blocks garbled grammar mashups like 'aki volume skip'
        # or 'previous aki ah key' while staying 100% snappy on real 'AAKI' / 'Hey AAKI'!
        matched_phrase = cleaned if cleaned in self._aliases else ""
        if not matched_phrase:
            return False, 0.0

        confs: list[float] = []
        if result_words:
            target_set = set(matched_phrase.split())
            confs = [
                float(item.get("conf", 0.0))
                for item in result_words
                if str(item.get("word", "")).lower() in target_set
            ]
        min_conf = min(confs) if confs else 1.0
        if unk_count > 0:
            threshold = 0.94 if noisy_room else 0.90
        elif " " in matched_phrase:
            threshold = 0.72 if noisy_room else 0.65
        else:
            threshold = 0.80 if noisy_room else 0.72
        return (min_conf >= threshold), min_conf

    def _match_offline_command(self, text: str, result_words: list[dict] | None = None) -> str | None:
        raw_tokens = text.strip().lower().split()
        if "[unk]" in raw_tokens:
            return None
        cleaned = " ".join(raw_tokens)
        action = self._cmd_phrases.get(cleaned)
        if not action:
            return None
        if result_words:
            confs = [float(item.get("conf", 0.0)) for item in result_words]
            if confs and min(confs) < 0.72:
                return None
        return action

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

            # Build direct one-shot offline command phrases (0 API tokens, instant local response!)
            self._cmd_phrases = {}
            if self._on_offline_command is not None:
                base_wake = self._aliases[0]  # e.g. 'aki'
                for suffix, action in _OFFLINE_COMMANDS:
                    phrase = f"{base_wake} {suffix}"
                    if all(_c.vosk_model_find_word(model._handle, w.encode("utf-8")) != -1 for w in phrase.split()):
                        self._cmd_phrases[phrase] = action

            grammar = json.dumps(self._aliases + list(self._cmd_phrases.keys()) + ["[unk]"])
            rec = KaldiRecognizer(model, self._sample_rate, grammar)
            rec.SetWords(True)
        except Exception as exc:
            log.warning("Vosk initialization failed: %s", exc)
            return

        sherpa_detector: _SherpaWakeDetector | None = None
        onnx_detector: _OnnxWakeDetector | None = None
        if self._wake_engine == "sherpa":
            try:
                sherpa_detector = _SherpaWakeDetector(_SHERPA_DIR)
                log.info("sherpa-onnx KWS wake-word model loaded (GigaSpeech 3.3M int8; Vosk handles offline commands).")
            except Exception as exc:
                log.warning("sherpa-onnx KWS unavailable (%s); falling back to Vosk wake-word matching.", exc)
        elif self._wake_engine == "onnx" or self._onnx_enabled:
            try:
                onnx_detector = _OnnxWakeDetector(_MODELS_DIR)
                log.info("Custom ONNX wake-word model loaded (aaki.onnx active; Vosk handles offline commands).")
            except Exception as exc:
                log.info("ONNX wake model not active (%s); using Vosk wake-word matching.", exc)
        else:
            log.info("Using clean Vosk wake-word matching (wake_word_engine=%s).", self._wake_engine)

        active_engine = "sherpa" if sherpa_detector is not None else ("onnx" if onnx_detector is not None else "vosk")
        log.info(
            "Wake-word listener ready for: %s (engine=%s, ignore_speaker_audio=%s)",
            ", ".join(self._aliases),
            active_engine,
            self._ignore_speaker_audio,
        )
        block = int(self._sample_rate * 0.1)  # 100 ms chunks = fewer wakeups = lower battery
        base_rms_threshold = 240.0  # minimum int16 RMS gate in quiet rooms
        max_rms_threshold = 480.0  # cap so noisy rooms never clip the 'ah-' of 'AAKI'
        noise_floor = 120.0  # slow ambient RMS estimate for adaptive noisy-room gating
        speaker_peak_threshold = 0.08  # Ignore wake word during noticeable speaker playback (not faint UI blips)
        speaker_hang_s = 0.45
        spk_meter = _SpeakerPeakMeter() if self._ignore_speaker_audio else None
        hang_until = 0.0
        spk_hang_until = 0.0
        last_spk_log = 0.0
        speech_streak = 0
        onnx_streak = 0

        try:
            while not self._stop.is_set():
                if not self._enabled or self._is_paused():
                    time.sleep(0.25)
                    continue

                # Fresh recognizer + tight post-session cooldown (0.6 s) so follow-up calls work fast
                rec.Reset()
                if sherpa_detector is not None:
                    sherpa_detector.reset()
                if onnx_detector is not None:
                    onnx_detector.reset()
                onnx_streak = 0
                self._cooldown_until = max(self._cooldown_until, time.monotonic() + 0.6)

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
                            # Block only during noticeable external speaker playback (skip AAKI's own chime),
                            # and keep sherpa-onnx warm (suppress triggering instead of wiping buffer!).
                            if spk_meter is not None and now >= self._ignore_spk_until:
                                spk_pk = spk_meter.peak()
                                if spk_pk >= speaker_peak_threshold:
                                    spk_hang_until = now + speaker_hang_s
                                    if now - last_spk_log >= 5.0:
                                        last_spk_log = now
                                        log.info("Wake suppressed by speaker output (peak=%.3f)", spk_pk)
                                if now < spk_hang_until:
                                    speech_streak = 0
                                    onnx_streak = 0
                                    hang_until = 0.0
                                    rec.Reset()
                                    if sherpa_detector is not None:
                                        sherpa_detector.feed_int16(data, self._sample_rate, allow_trigger=False)
                                    if onnx_detector is not None:
                                        onnx_detector.feed_int16(data)
                                    continue
                            arr = data[:, 0].astype(np.float32)
                            if not arr.size:
                                continue
                            rms = float(np.sqrt(np.mean(arr * arr)))
                            peak = float(np.max(np.abs(arr)))
                            crest = peak / (rms + 1e-6)
                            # Slowly adapt ambient noise floor during non-speech windows
                            if now > hang_until and rms < max(base_rms_threshold * 1.4, noise_floor * 1.6):
                                noise_floor = (noise_floor * 0.96) + (rms * 0.04)
                            noisy_room = noise_floor > 260.0
                            # Clamp threshold so room noise never swallows the first syllable ('ah-') of 'AAKI'
                            rms_threshold = min(max_rms_threshold, max(base_rms_threshold, noise_floor * 1.9))
                            min_streak = 2  # keep 200 ms so the opening syllable isn't clipped
                            # Reject sharp keyboard key-click transients (high crest factor)
                            if rms >= rms_threshold and crest < 7.5:
                                speech_streak += 1
                                if speech_streak >= min_streak:
                                    hang_until = now + 1.1
                            else:
                                speech_streak = 0
                            # Primary pretrained sherpa-onnx KWS detector (10k hrs GigaSpeech, zero training)
                            if sherpa_detector is not None:
                                kw_hit = sherpa_detector.feed_int16(data, self._sample_rate)
                                if kw_hit:
                                    rec.Reset()
                                    sherpa_detector.reset()
                                    self._cooldown_until = now + 3.5
                                    log.info(
                                        "sherpa-onnx wake word detected: %r (rms=%.0f, noise=%.0f)",
                                        kw_hit,
                                        rms,
                                        noise_floor,
                                    )
                                    self._on_wake()
                                    continue
                            # Optional legacy custom ONNX wake-word check
                            if onnx_detector is not None:
                                onnx_score = onnx_detector.feed_int16(data)
                                onnx_thr = 0.72 if noisy_room else 0.62
                                spike_thr = 0.84 if noisy_room else 0.75
                                strong_rms = rms >= max(160.0, noise_floor * 1.6)
                                if onnx_score >= onnx_thr and strong_rms:
                                    onnx_streak += 1
                                else:
                                    onnx_streak = 0
                                if (onnx_streak >= 2) or (onnx_score >= spike_thr and strong_rms):
                                    rec.Reset()
                                    onnx_detector.reset()
                                    onnx_streak = 0
                                    self._cooldown_until = now + 3.5
                                    log.info(
                                        "ONNX wake word detected: aaki (score=%.3f, rms=%.0f, noise=%.0f)",
                                        onnx_score,
                                        rms,
                                        noise_floor,
                                    )
                                    self._on_wake()
                                    continue
                                elif onnx_score >= 0.50 and strong_rms:
                                    log.info(
                                        "ONNX wake near-miss: score=%.3f rms=%.0f noise=%.0f",
                                        onnx_score,
                                        rms,
                                        noise_floor,
                                    )
                            if now > hang_until:
                                continue
                            pcm = data.tobytes()
                            if rec.AcceptWaveform(pcm):
                                res = json.loads(rec.Result())
                                text = res.get("text", "")
                                res_words = res.get("result")
                                # Check instant offline commands first (0 API tokens, exact phrase only!)
                                cmd = self._match_offline_command(text, res_words)
                                if cmd and self._on_offline_command:
                                    rec.Reset()
                                    if sherpa_detector is not None:
                                        sherpa_detector.reset()
                                    if onnx_detector is not None:
                                        onnx_detector.reset()
                                    self._cooldown_until = now + 1.8
                                    log.info("Offline command detected: %r -> %s (0 tokens)", text, cmd)
                                    self._on_offline_command(cmd)
                                    continue
                                # Vosk wake fallback only when sherpa-onnx is not active (avoids false wakes
                                # on ordinary speech loosely matching single-word 'aki').
                                if sherpa_detector is None:
                                    ok, conf = self._matches(text, res_words, noisy_room=noisy_room)
                                    if ok:
                                        rec.Reset()
                                        if onnx_detector is not None:
                                            onnx_detector.reset()
                                        onnx_streak = 0
                                        self._cooldown_until = now + 3.5
                                        log.info("Vosk wake word detected: %r (conf=%.2f, noise=%.0f)", text, conf, noise_floor)
                                        self._on_wake()
                                    elif text and any(w != "[unk]" for w in text.split()):
                                        log.info("Ignored low-confidence wake guess: %r (conf=%.2f, noise=%.0f)", text, conf, noise_floor)
                except Exception as exc:
                    log.warning("Wake-word stream error: %s", exc)
                    time.sleep(1.0)
        finally:
            if spk_meter is not None:
                spk_meter.close()
