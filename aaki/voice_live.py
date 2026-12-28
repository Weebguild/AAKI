"""Real-time bidirectional Gemini Live voice engine with audio-reactive levels & tools."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types

from aaki.action_fx import map_tool_to_action
from aaki.config import build_system_instruction, get_api_keys, load_config, load_state, save_state
from aaki.reminders import ReminderManager
from aaki.tools import TimerManager, ToolExecutor, capture_screen_jpeg
from aaki.wakeword import _SpeakerPeakMeter

log = logging.getLogger("aaki.live")


def _rms_norm(pcm_int16: bytes) -> float:
    """Compute normalized RMS loudness (0.0..1.0) from int16 PCM bytes."""
    if not pcm_int16:
        return 0.0
    arr = np.frombuffer(pcm_int16, dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(arr * arr))) / 32768.0
    return min(1.0, rms * 6.5)


class GeminiLiveEngine:
    """Manages an on-demand Gemini Live WebSocket session in a background asyncio thread."""

    def __init__(
        self,
        on_state: Callable[[str, str], None],
        on_level: Callable[[float], None],
        timers: TimerManager,
        reminders: ReminderManager | None = None,
        on_pin_change: Callable[[bool], None] | None = None,
        on_ghost_change: Callable[[bool], None] | None = None,
        on_hide_now: Callable[[], None] | None = None,
        on_vision_change: Callable[[bool], None] | None = None,
        on_preview_state: Callable[[str, float], None] | None = None,
        on_start_dictation: Callable[[bool], None] | None = None,
        on_action_fx: Callable[[str], None] | None = None,
    ) -> None:
        self._on_state = on_state
        self._on_level = on_level
        self._timers = timers
        self._reminders = reminders
        self._on_pin_change = on_pin_change
        self._on_ghost_change = on_ghost_change
        self._on_hide_now = on_hide_now
        self._on_vision_change = on_vision_change
        self._on_preview_state = on_preview_state
        self._on_start_dictation = on_start_dictation
        self._on_action_fx = on_action_fx
        self._vision_mode = False
        self._vision_pulse_timer: threading.Timer | None = None
        self._pending_sleep = False
        self._pending_hide = False
        self._pending_since = 0.0
        self._pending_turn_done = False
        self._post_task_done = False
        self._speech_hits = 0
        self._speaker_playing = False
        self._last_vision_thumb: np.ndarray | None = None
        self._last_vision_sent_at = 0.0
        self._key_cooldowns: dict[str, float] = self._load_cooldowns()
        self._last_key_index = 0

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_event: asyncio.Event | None = None
        self._session: Any = None
        self._active = False
        self._muted = False
        self._send_screen_on_start = False

        self._out_q: queue.Queue[bytes] = queue.Queue()
        self._speaking = False
        self._speak_end_at = 0.0
        self._fading_out = False
        self._fade_gain = 1.0
        self._clear_out_buf = False
        self._drop_until = 0.0
        self._barge_open_until = 0.0
        self._barge_hits = 0
        self._last_activity = time.monotonic()
        self._tools = ToolExecutor(
            timers=self._timers,
            reminders=self._reminders,
            on_screen_request=self.send_screen,
            on_sleep_request=self._request_sleep,
            on_pin_change=self._on_pin_change,
            on_ghost_change=self._on_ghost_change,
            on_hide_now=self._request_hide,
            on_vision_change=self.set_vision_mode,
            on_preview_state=self._on_preview_state,
            on_start_dictation=self._on_start_dictation,
            get_key_status=self.get_key_status,
        )

    @staticmethod
    def _key_hash(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    def _load_cooldowns(self) -> dict[str, float]:
        raw = load_state().get("key_cooldowns") or {}
        now = time.time()
        return {k: float(v) for k, v in raw.items() if float(v) > now}

    def _mark_cooldown(self, api_key: str, seconds: float = 7200.0) -> None:
        kh = self._key_hash(api_key)
        until = time.time() + seconds
        self._key_cooldowns[kh] = until
        state = load_state()
        now = time.time()
        cleaned = {k: v for k, v in self._key_cooldowns.items() if v > now}
        state["key_cooldowns"] = cleaned
        save_state(state)

    def _request_sleep(self) -> None:
        self._pending_sleep = True
        self._pending_turn_done = False
        self._pending_since = time.monotonic()

    def _request_hide(self) -> None:
        self._pending_sleep = True
        self._pending_hide = True
        self._pending_turn_done = False
        self._pending_since = time.monotonic()

    @property
    def active(self) -> bool:
        return self._active

    @property
    def muted(self) -> bool:
        return self._muted

    def get_key_status(self) -> dict[str, Any]:
        keys = get_api_keys()
        total = len(keys)
        now = time.time()
        cooling = [i + 1 for i, k in enumerate(keys) if now < self._key_cooldowns.get(self._key_hash(k), 0.0)]
        active = self._last_key_index if 1 <= self._last_key_index <= total else (1 if total else 0)
        avail = total - len(cooling)
        summary = (
            f"API key #{active} of {total}"
            + (f" ({len(cooling)} cooling down: {', '.join(f'#{n}' for n in cooling)})" if cooling else " (all keys ready)")
            if total
            else "No API keys configured"
        )
        return {
            "active_key_number": active,
            "total_keys": total,
            "available_keys": avail,
            "cooling_down_keys": cooling,
            "summary": summary,
        }

    def _ordered_available_keys(self) -> list[tuple[int, str]]:
        keys = get_api_keys()
        now = time.time()
        avail = [(i, k) for i, k in enumerate(keys) if now >= self._key_cooldowns.get(self._key_hash(k), 0.0)]
        # If every key is on cooldown, still try them in order (oldest cooldown first)
        if not avail and keys:
            avail = sorted(enumerate(keys), key=lambda ik: self._key_cooldowns.get(self._key_hash(ik[1]), 0.0))
        return avail

    @staticmethod
    def _is_quota_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            tok in msg
            for tok in ("quota", "resource_exhausted", "429", "1011", "rate limit", "billing", "exceeded")
        )

    def start_session(self, send_screen: bool = False) -> None:
        if self._active:
            if send_screen:
                self.send_screen()
            return
        keys = get_api_keys()
        if not keys:
            self._on_state("error", "Missing GEMINI_API_KEY in .env")
            return
        self._send_screen_on_start = send_screen
        self._active = True
        self._muted = False
        self._on_state("connecting", "Connecting to Gemini Live...")
        self._thread = threading.Thread(
            target=self._thread_main,
            daemon=True,
            name="aaki-live",
        )
        self._thread.start()

    def stop_session(self) -> None:
        if not self._active:
            return
        self._active = False
        self._vision_mode = False
        self._pending_sleep = False
        self._pending_hide = False
        self._pending_turn_done = False
        self._post_task_done = False
        self._speech_hits = 0
        if self._vision_pulse_timer:
            self._vision_pulse_timer.cancel()
            self._vision_pulse_timer = None
        if self._on_vision_change:
            self._on_vision_change(False)
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        self._fading_out = True
        self._clear_out_buf = True
        self._drop_until = time.monotonic() + 1.0
        self._clear_playback()
        self._on_level(0.0)
        self._on_state("idle", "Idle")

    def toggle_session(self, send_screen: bool = False) -> None:
        if self._active:
            if send_screen:
                self.send_screen()
            else:
                self.stop_session()
        else:
            self.start_session(send_screen=send_screen)

    def toggle_mute(self) -> bool:
        self._muted = not self._muted
        if self._active:
            self._on_state("muted" if self._muted else "listening", "Muted" if self._muted else "Listening")
        return self._muted

    def _pulse_vision(self, seconds: float = 4.5) -> None:
        if self._on_vision_change:
            self._on_vision_change(True)
        if self._vision_pulse_timer:
            self._vision_pulse_timer.cancel()
        if not self._vision_mode:
            t = threading.Timer(seconds, lambda: self._on_vision_change(False) if (self._on_vision_change and not self._vision_mode) else None)
            t.daemon = True
            self._vision_pulse_timer = t
            t.start()

    def set_vision_mode(self, enabled: bool) -> None:
        self._vision_mode = bool(enabled)
        if self._vision_pulse_timer:
            self._vision_pulse_timer.cancel()
            self._vision_pulse_timer = None
        if self._on_vision_change:
            self._on_vision_change(self._vision_mode)
        if self._vision_mode:
            if not self._active:
                self.start_session(send_screen=True)
            else:
                self.send_screen()

    def send_screen(self) -> None:
        self._pulse_vision(4.5)
        if not self._active or not self._loop or not self._session:
            return
        asyncio.run_coroutine_threadsafe(self._push_screen(), self._loop)

    def _clear_playback(self) -> None:
        while not self._out_q.empty():
            try:
                self._out_q.get_nowait()
            except queue.Empty:
                break

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            candidates = self._ordered_available_keys()
            total = len(candidates)
            last_exc: Exception | None = None
            for attempt, (idx, api_key) in enumerate(candidates):
                if not self._active or self._stop_event.is_set():
                    break
                self._last_key_index = idx + 1
                try:
                    if attempt > 0:
                        log.info("Falling back to Gemini API key #%d (of %d)...", idx + 1, total)
                        self._on_state("connecting", f"Switching to backup key #{idx + 1}...")
                    loop.run_until_complete(self._run_session(api_key))
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if self._is_quota_error(exc) and attempt + 1 < total:
                        log.warning("Gemini API key #%d hit quota/limit; cooling down 2h and trying next key.", idx + 1)
                        self._mark_cooldown(api_key, 7200.0)
                        self._clear_playback()
                        continue
                    if self._is_quota_error(exc):
                        self._mark_cooldown(api_key, 7200.0)
                    break
            if last_exc is not None:
                log.exception("Gemini Live session error", exc_info=last_exc)
                if self._is_quota_error(last_exc):
                    msg = f"All {total} Gemini key(s) hit quota limit" if total > 1 else "Gemini quota exceeded (add fallback keys in .env)"
                    self._on_state("error", msg)
                else:
                    self._on_state("error", str(last_exc)[:120])
        finally:
            self._active = False
            self._session = None
            self._clear_playback()
            self._on_level(0.0)
            loop.close()
            self._loop = None
            self._stop_event = None

    async def _push_screen(self) -> None:
        if not self._session:
            return
        try:
            jpeg = await asyncio.to_thread(capture_screen_jpeg)
            await self._session.send_realtime_input(
                media=types.Blob(data=jpeg, mime_type="image/jpeg")
            )
            log.info("Sent screen snapshot (%d bytes)", len(jpeg))
        except Exception as exc:
            log.warning("Failed to send screen snapshot: %s", exc)

    async def _run_session(self, api_key: str) -> None:
        cfg = load_config()
        model = str(cfg.get("model", "gemini-live-1"))
        voice = str(cfg.get("voice", "Charon"))
        audio_cfg = cfg.get("audio", {}) or {}
        in_rate = int(audio_cfg.get("input_sample_rate", 16000))
        out_rate = int(audio_cfg.get("output_sample_rate", 24000))
        chunk_ms = int(audio_cfg.get("chunk_ms", 40))
        echo_guard = bool(audio_cfg.get("echo_guard", True))
        barge_in_enabled = bool(audio_cfg.get("barge_in_enabled", False))
        barge_in_threshold = float(audio_cfg.get("barge_in_threshold", 0.35))
        idle_timeout_s = float(audio_cfg.get("idle_timeout_s", 10))
        post_task_timeout_s = float(audio_cfg.get("post_task_timeout_s", 4))
        in_block = max(256, int(in_rate * chunk_ms / 1000))
        self._last_activity = time.monotonic()

        system_instruction = build_system_instruction(cfg)
        declarations = self._tools.declarations()

        live_config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                )
            ),
            system_instruction=types.Content(
                parts=[types.Part.from_text(text=system_instruction)]
            ),
            tools=[types.Tool(function_declarations=declarations)],
        )

        client = genai.Client(
            api_key=api_key,
            http_options={"api_version": "v1beta"},
        )

        in_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)
        loop = asyncio.get_running_loop()

        def mic_callback(indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            if self._muted or not self._active:
                return
            pcm = indata.tobytes()
            level = _rms_norm(pcm)
            now = time.monotonic()
            in_playback = (
                self._speaking
                or not self._out_q.empty()
                or now < self._speak_end_at
            )
            if echo_guard and in_playback:
                if not barge_in_enabled:
                    self._barge_hits = 0
                    return
                if level >= barge_in_threshold:
                    self._barge_hits += 1
                    if self._barge_hits >= 2:
                        if now >= self._barge_open_until:
                            log.info("Barge-in gate opened (level=%.2f)", level)
                        self._barge_open_until = now + 1.6
                        self._last_activity = now
                else:
                    self._barge_hits = 0
                if now >= self._barge_open_until:
                    return
            else:
                self._barge_hits = 0
                self._on_level(level)
                # Sustained-voice check: ignore ambient noise, fan hum, keyboard clicks & speaker playback
                # so real silence reliably triggers the idle timeout and saves API quota!
                arr_i16 = indata[:, 0].astype(np.float32)
                peak = float(np.max(np.abs(arr_i16))) / 32768.0 if arr_i16.size else 0.0
                rms_f = float(np.sqrt(np.mean(arr_i16 * arr_i16))) / 32768.0 + 1e-6 if arr_i16.size else 1e-6
                crest = peak / rms_f
                is_speech_like = (not self._speaker_playing) and level >= 0.14 and crest < 8.0
                if is_speech_like:
                    self._speech_hits += 1
                    if self._speech_hits >= 4:  # >=160 ms sustained human speech
                        self._last_activity = now
                        self._post_task_done = False
                else:
                    self._speech_hits = 0
            try:
                loop.call_soon_threadsafe(in_queue.put_nowait, pcm)
            except asyncio.QueueFull:
                pass

        out_buf = bytearray()

        def spk_callback(outdata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
            needed = frames * 2  # int16 mono = 2 bytes/sample
            while len(out_buf) < needed:
                try:
                    out_buf.extend(self._out_q.get_nowait())
                except queue.Empty:
                    break
            if len(out_buf) >= needed:
                chunk = bytes(out_buf[:needed])
                del out_buf[:needed]
                samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32)
                if self._fading_out:
                    step = 1.0 / max(1.0, out_rate * 0.08 / frames)
                    g0 = self._fade_gain
                    g1 = max(0.0, g0 - step)
                    env = np.linspace(g0, g1, frames, dtype=np.float32)
                    samples *= env
                    self._fade_gain = g1
                    if g1 <= 0.001:
                        out_buf.clear()
                        self._clear_playback()
                        self._clear_out_buf = False
                        self._fading_out = False
                        self._fade_gain = 1.0
                        self._speaking = False
                        self._on_level(0.0)
                elif self._clear_out_buf:
                    out_buf.clear()
                    self._clear_playback()
                    self._clear_out_buf = False
                    self._speaking = False
                    samples.fill(0.0)
                    self._on_level(0.0)
                else:
                    self._fade_gain = 1.0
                    self._speaking = True
                    self._on_level(_rms_norm(chunk))
                outdata[:, 0] = np.clip(samples, -32768.0, 32767.0).astype(np.int16)
            else:
                if out_buf:
                    rem = bytes(out_buf)
                    out_buf.clear()
                    arr = np.frombuffer(rem, dtype=np.int16).astype(np.float32)
                    if self._fading_out:
                        arr *= np.linspace(self._fade_gain, 0.0, arr.size, dtype=np.float32)
                        self._fading_out = False
                        self._fade_gain = 1.0
                        self._clear_out_buf = False
                    outdata[: arr.size, 0] = np.clip(arr, -32768.0, 32767.0).astype(np.int16)
                    outdata[arr.size :, 0] = 0
                else:
                    outdata.fill(0)
                    self._fading_out = False
                    self._fade_gain = 1.0
                    if self._speaking:
                        self._speaking = False
                        self._speak_end_at = time.monotonic() + 0.35
                        self._last_activity = time.monotonic()
                        self._on_level(0.0)
                        if self._active and not self._muted:
                            self._on_state("listening", "Listening")

        async with client.aio.live.connect(model=model, config=live_config) as session:
            stop_event = self._stop_event
            if not self._active or stop_event is None:
                return
            opened_at = time.monotonic()
            self._last_activity = opened_at
            self._speech_hits = 0
            self._clear_out_buf = False
            self._drop_until = 0.0
            self._last_vision_thumb = None
            self._last_vision_sent_at = 0.0
            log.info("Live session opened (key #%d).", self._last_key_index)
            self._session = session
            self._on_state("listening", "Listening")

            if self._send_screen_on_start:
                await self._push_screen()

            with (
                sd.InputStream(
                    samplerate=in_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=in_block,
                    callback=mic_callback,
                ),
                sd.OutputStream(
                    samplerate=out_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=max(256, int(out_rate * chunk_ms / 1000)),
                    callback=spk_callback,
                ),
            ):

                async def send_loop() -> None:
                    while self._active and not (self._stop_event and self._stop_event.is_set()):
                        try:
                            pcm = await asyncio.wait_for(in_queue.get(), timeout=0.15)
                        except asyncio.TimeoutError:
                            continue
                        await session.send_realtime_input(
                            audio=types.Blob(data=pcm, mime_type=f"audio/pcm;rate={in_rate}")
                        )

                async def recv_loop() -> None:
                    while self._active and not (self._stop_event and self._stop_event.is_set()):
                        async for msg in session.receive():
                            if not self._active or (self._stop_event and self._stop_event.is_set()):
                                break
                            sc = getattr(msg, "server_content", None)
                            if sc:
                                if getattr(sc, "interrupted", False):
                                    self._fading_out = True
                                    self._clear_out_buf = True
                                    self._drop_until = time.monotonic() + 0.45
                                    self._clear_playback()
                                    self._last_activity = time.monotonic()
                                    self._on_state("listening", "Listening")
                                mt = getattr(sc, "model_turn", None)
                                if mt and getattr(mt, "parts", None):
                                    now_rx = time.monotonic()
                                    if now_rx < self._drop_until:
                                        # Drop stale trailing audio chunks from an interrupted/stopped turn
                                        continue
                                    for part in mt.parts:
                                        inline = getattr(part, "inline_data", None)
                                        if inline and getattr(inline, "data", None):
                                            self._fading_out = False
                                            self._fade_gain = 1.0
                                            self._clear_out_buf = False
                                            self._last_activity = now_rx
                                            self._on_state("speaking", "Speaking")
                                            self._out_q.put(inline.data)
                                if getattr(sc, "turn_complete", False):
                                    self._drop_until = 0.0
                                    self._last_activity = time.monotonic()
                                    if self._pending_sleep:
                                        self._pending_turn_done = True
                                    if self._out_q.empty():
                                        self._on_state("muted" if self._muted else "listening", "Listening")

                            tc = getattr(msg, "tool_call", None)
                            if tc and getattr(tc, "function_calls", None):
                                self._last_activity = time.monotonic()
                                self._on_state("thinking", "Thinking...")
                                responses = []
                                _QUICK_TASKS = {
                                    "set_timer", "adjust_timer", "control_timer", "reminder",
                                    "open_app", "open_url", "close_app", "snap_window",
                                    "set_volume", "set_brightness", "media_control",
                                    "power_action", "add_note", "open_path",
                                    "clipboard_write", "search_youtube",
                                }
                                for fc in tc.function_calls:
                                    if fc.name in _QUICK_TASKS and not self._vision_mode:
                                        self._post_task_done = True
                                    fx_act = map_tool_to_action(fc.name, dict(fc.args or {}))
                                    if fx_act and self._on_action_fx:
                                        self._on_action_fx(fx_act)
                                    res = await asyncio.to_thread(
                                        self._tools.execute, fc.name, dict(fc.args or {})
                                    )
                                    responses.append(
                                        types.FunctionResponse(
                                            id=fc.id,
                                            name=fc.name,
                                            response=res,
                                        )
                                    )
                                await session.send_tool_response(function_responses=responses)

                async def idle_watchdog() -> None:
                    spk_meter = _SpeakerPeakMeter() if bool(audio_cfg.get("ignore_speaker_audio", True)) else None
                    spk_hang_until = 0.0
                    try:
                        while self._active and not (self._stop_event and self._stop_event.is_set()):
                            await asyncio.sleep(0.2)
                            now = time.monotonic()

                            if spk_meter is not None:
                                if spk_meter.peak() >= 0.025:
                                    spk_hang_until = now + 0.55
                                self._speaker_playing = now < spk_hang_until

                            # Wait for AAKI to finish speaking its goodbye before sleeping/hiding!
                            if self._pending_sleep:
                                elapsed = now - self._pending_since
                                silent_and_empty = (
                                    not self._speaking
                                    and self._out_q.empty()
                                    and now >= self._speak_end_at
                                )
                                audio_drained = silent_and_empty and (
                                    self._pending_turn_done or elapsed >= 2.2
                                )
                                timed_out = elapsed >= 6.0
                                if audio_drained or timed_out:
                                    should_hide = self._pending_hide
                                    self._pending_sleep = False
                                    self._pending_hide = False
                                    self._pending_turn_done = False
                                    self._active = False
                                    if self._stop_event:
                                        self._stop_event.set()
                                    self._on_state("idle", "Idle")
                                    if should_hide and self._on_hide_now:
                                        self._on_hide_now()
                                    break
                                continue

                            if idle_timeout_s <= 0:
                                continue
                            if self._speaking or not self._out_q.empty():
                                self._last_activity = now
                                continue
                            active_timeout = post_task_timeout_s if self._post_task_done else idle_timeout_s
                            if now - self._last_activity >= active_timeout:
                                log.info(
                                    "Idle timeout (%.0fs%s) reached; closing live session to save quota.",
                                    active_timeout,
                                    ", post-task" if self._post_task_done else "",
                                )
                                self._post_task_done = False
                                self._active = False
                                if self._stop_event:
                                    self._stop_event.set()
                                self._on_state("idle", "Idle")
                                break
                    finally:
                        self._speaker_playing = False
                        if spk_meter is not None:
                            spk_meter.close()

                async def vision_loop() -> None:
                    while self._active and not stop_event.is_set():
                        await asyncio.sleep(8.0)
                        if not (self._vision_mode and self._active):
                            continue
                        try:
                            jpeg = await asyncio.to_thread(capture_screen_jpeg)
                            # Fast 16x16 thumbnail diff: skip unchanged frames to save Vision tokens!
                            import io as _io
                            from PIL import Image as _Image

                            with _Image.open(_io.BytesIO(jpeg)) as im:
                                thumb = np.asarray(im.convert("L").resize((16, 16)), dtype=np.float32)
                            now = time.monotonic()
                            diff = (
                                float(np.mean(np.abs(thumb - self._last_vision_thumb)))
                                if self._last_vision_thumb is not None
                                else 999.0
                            )
                            heartbeat_due = (now - self._last_vision_sent_at) >= 30.0
                            if diff < 2.5 and not heartbeat_due:
                                continue
                            self._last_vision_thumb = thumb
                            self._last_vision_sent_at = now
                            if self._session and self._active:
                                await self._session.send_realtime_input(
                                    media=types.Blob(data=jpeg, mime_type="image/jpeg")
                                )
                                log.info("Sent screen snapshot (%d bytes, diff=%.1f)", len(jpeg), diff)
                        except Exception as exc:
                            log.warning("Vision snapshot skipped: %s", exc)

                send_task = asyncio.create_task(send_loop())
                recv_task = asyncio.create_task(recv_loop())
                idle_task = asyncio.create_task(idle_watchdog())
                vision_task = asyncio.create_task(vision_loop())
                stop_task = asyncio.create_task(stop_event.wait())

                done, pending = await asyncio.wait(
                    {send_task, recv_task, idle_task, vision_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            log.info("Live session closed (duration=%.1fs).", time.monotonic() - opened_at)

        if self._active:
            self._on_state("idle", "Idle")
