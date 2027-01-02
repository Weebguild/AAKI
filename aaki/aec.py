"""Lightweight real-time Acoustic Echo Canceller (pure NumPy, zero C deps).

Uses an overlap-save Frequency-Domain NLMS (FDNLMS) adaptive filter paired with:
- Fast vectorized far-end resampling (e.g. 24 kHz speaker -> 16 kHz mic).
- Automatic coarse acoustic-delay tracking via normalized cross-correlation
  (handles typical Windows WASAPI speaker->mic round-trip latency of 0-220 ms).
- Double-talk detection (DTD) that freezes adaptation when the user speaks over
  AAKI so barge-in speech never corrupts the echo filter.
- Mild residual echo suppression (NLP) only when far-end is active and no
  double-talk is present.
"""

from __future__ import annotations

import threading
import numpy as np


_resample_cache: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]] = {}


def _resample_linear(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Fast vectorized linear resampling with cached index grids (zero alloc per audio tick)."""
    if src_rate == dst_rate or x.size == 0:
        return x
    dst_len = max(1, int(round(x.size * (dst_rate / float(src_rate)))))
    if dst_len == x.size:
        return x
    key = (x.size, src_rate, dst_rate)
    cached = _resample_cache.get(key)
    if cached is None:
        src_idx = np.linspace(0.0, float(x.size - 1), dst_len, dtype=np.float32)
        base_idx = np.arange(x.size, dtype=np.float32)
        cached = (src_idx, base_idx)
        _resample_cache[key] = cached
    src_idx, base_idx = cached
    return np.interp(src_idx, base_idx, x).astype(np.float32)


class AcousticEchoCanceller:
    """Thread-safe overlap-save FDNLMS acoustic echo canceller.

    `feed_far_end()` is called from the speaker output callback (e.g. 24 kHz).
    `process()` is called from the microphone input callback (e.g. 16 kHz).
    """

    def __init__(
        self,
        in_rate: int = 16000,
        out_rate: int = 24000,
        block_size: int = 320,
        filter_len: int = 512,
        step_size: float = 0.55,
        max_delay_ms: float = 360.0,
    ) -> None:
        self._in_rate = int(in_rate)
        self._out_rate = int(out_rate)
        # Ensure power-of-2 FFT size covering filter + block
        self._block = int(block_size)
        self._filter_len = int(filter_len)
        fft_size = 1
        while fft_size < self._block + self._filter_len:
            fft_size <<= 1
        self._fft = fft_size
        self._n_bins = self._fft // 2 + 1

        self._mu = float(step_size)
        self._max_delay = max(0, int(self._in_rate * max_delay_ms / 1000.0))
        self._far_cap = max(self._in_rate, self._max_delay + self._fft * 4)

        self._lock = threading.Lock()
        self._far_ring = np.zeros(self._far_cap, dtype=np.float32)
        self._far_write = 0
        self._far_avail = 0
        self._far_read_lag = 0  # adaptive estimated delay in samples
        self._far_since_corr = 0
        self._far_block_cursor = 0  # exact read pointer for current mic block stream
        self._cursor_valid = False

        # Per-stream staging buffers so arbitrary callback sizes work seamlessly
        self._mic_rem = np.zeros(0, dtype=np.float32)
        self._far_frame = np.zeros(self._fft, dtype=np.float32)

        # FDNLMS adaptive filter state
        self._W = np.zeros(self._n_bins, dtype=np.complex64)
        self._power = np.full(self._n_bins, 1e-4, dtype=np.float32)
        self._far_active_until = 0
        self._sample_clock = 0
        self._erle_ema = 1.0
        self._last_double_talk = False
        self._last_far_rms = 0.0
        self._last_echo_rms = 0.0

    def reset(self) -> None:
        """Clear filter weights and buffers (call when opening/closing a session)."""
        with self._lock:
            self._far_ring.fill(0.0)
            self._far_write = 0
            self._far_avail = 0
            self._far_read_lag = 0
            self._far_since_corr = 0
            self._far_block_cursor = 0
            self._cursor_valid = False
            self._mic_rem = np.zeros(0, dtype=np.float32)
            self._far_frame.fill(0.0)
            self._W.fill(0.0)
            self._power.fill(1e-4)
            self._far_active_until = 0
            self._sample_clock = 0
            self._erle_ema = 1.0
            self._last_double_talk = False
            self._last_far_rms = 0.0
            self._last_echo_rms = 0.0

    @property
    def is_double_talk(self) -> bool:
        return self._last_double_talk

    @property
    def erle_db(self) -> float:
        return float(10.0 * np.log10(max(1.0, self._erle_ema)))

    def feed_far_end(self, pcm_int16: np.ndarray) -> None:
        """Push speaker output samples (mono int16 or float32) into the reference buffer."""
        if pcm_int16 is None or pcm_int16.size == 0:
            return
        x = pcm_int16.astype(np.float32, copy=False)
        if pcm_int16.dtype == np.int16:
            x = x / 32768.0
        if x.ndim > 1:
            x = x[:, 0]
        x16 = _resample_linear(x, self._out_rate, self._in_rate)
        n = x16.size
        if n == 0:
            return
        with self._lock:
            if n >= self._far_cap:
                self._far_ring[:] = x16[-self._far_cap :]
                self._far_write = 0
                self._far_avail = self._far_cap
            else:
                end = self._far_write + n
                if end <= self._far_cap:
                    self._far_ring[self._far_write : end] = x16
                else:
                    first = self._far_cap - self._far_write
                    self._far_ring[self._far_write :] = x16[:first]
                    self._far_ring[: n - first] = x16[first:]
                self._far_write = end % self._far_cap
                self._far_avail = min(self._far_cap, self._far_avail + n)

    def _read_ring_at(self, end_idx: int, length: int) -> np.ndarray:
        """Read `length` contiguous samples ending at circular index `end_idx`."""
        end = end_idx % self._far_cap
        start = (end - length) % self._far_cap
        if start < end:
            return self._far_ring[start:end].copy()
        return np.concatenate((self._far_ring[start:], self._far_ring[:end]))

    def _estimate_delay(self, mic_block: np.ndarray) -> None:
        """Coarsely align speaker->mic acoustic delay using FFT cross-correlation."""
        b = mic_block.size
        search = self._max_delay + b
        if self._far_avail < search:
            return
        ref = self._read_ring_at(self._far_write, search)
        ref_rms = float(np.sqrt(np.mean(ref * ref)))
        mic_rms = float(np.sqrt(np.mean(mic_block * mic_block)))
        if ref_rms < 0.01 or mic_rms < 0.008:
            return
        n_fft = 1
        while n_fft < search + b:
            n_fft <<= 1
        # corr[p] peaks when mic_block aligns with ref[p : p + b]
        R = np.fft.rfft(ref, n=n_fft)
        M = np.fft.rfft(mic_block, n=n_fft)
        corr = np.fft.irfft(R * np.conj(M), n=n_fft)
        valid = corr[: self._max_delay + 1]
        best = int(np.argmax(np.abs(valid)))
        peak = float(np.abs(valid[best]))
        norm = float(np.linalg.norm(mic_block) * np.linalg.norm(ref[best : best + b]) + 1e-6)
        if peak / norm > 0.18:
            # Place a small 64-sample safety lead so causal FIR captures pre-peak & room tail.
            # Subtract b because _process_block advances cursor by +b immediately before reading.
            target_end = (self._far_write - (self._max_delay - best) + 64) % self._far_cap
            est_lag = (self._far_write - target_end) % self._far_cap
            if not self._cursor_valid or abs(est_lag - self._far_read_lag) > self._block:
                self._far_read_lag = est_lag
                self._far_block_cursor = (target_end - b) % self._far_cap
                self._cursor_valid = True
                self._W.fill(0.0)
                self._far_frame.fill(0.0)
            else:
                self._far_read_lag = int(round(0.7 * self._far_read_lag + 0.3 * est_lag))

    def _process_block(self, mic_blk: np.ndarray) -> np.ndarray:
        """Run one `self._block`-sample overlap-save FDNLMS step."""
        b = self._block
        fft_n = self._fft
        self._sample_clock += b

        # Re-estimate coarse delay rapidly while unlocked, periodically once locked
        self._far_since_corr += b
        corr_interval = int(self._in_rate * 0.16) if not self._cursor_valid else self._in_rate // 2
        if self._far_avail >= (self._max_delay + b) and (
            not self._cursor_valid or self._far_since_corr >= corr_interval
        ):
            self._estimate_delay(mic_blk)
            self._far_since_corr = 0

        if not self._cursor_valid or self._far_avail < b:
            self._last_double_talk = False
            self._last_echo_rms = 0.0
            return mic_blk

        # Advance cursor cleanly by b samples for each consecutive mic block
        self._far_block_cursor = (self._far_block_cursor + b) % self._far_cap
        # Safety clamp: never let cursor overtake write pointer or fall beyond ring capacity
        lag_now = (self._far_write - self._far_block_cursor) % self._far_cap
        if lag_now > self._far_avail - b:
            self._far_block_cursor = (self._far_write - self._far_read_lag) % self._far_cap

        far_new = self._read_ring_at(self._far_block_cursor, b)
        far_rms_now = float(np.sqrt(np.mean(far_new * far_new)))
        self._last_far_rms = far_rms_now

        if far_rms_now > 0.008:
            # Keep residual suppression gently armed for 180 ms tail after speaker stops
            self._far_active_until = self._sample_clock + int(self._in_rate * 0.18)

        # Shift far-end overlap-save buffer
        self._far_frame[:-b] = self._far_frame[b:]
        self._far_frame[-b:] = far_new

        # If far-end has been silent well past room tail, pass mic straight through
        if self._sample_clock > self._far_active_until:
            self._last_double_talk = False
            self._last_echo_rms = 0.0
            return mic_blk

        X = np.fft.rfft(self._far_frame, n=fft_n)
        y_full = np.fft.irfft(X * self._W, n=fft_n)
        y = y_full[-b:].astype(np.float32)

        e = mic_blk - y

        mic_p = float(np.mean(mic_blk * mic_blk)) + 1e-8
        err_p = float(np.mean(e * e)) + 1e-8
        echo_p = float(np.mean(y * y)) + 1e-8
        far_p = float(np.mean(far_new * far_new)) + 1e-8

        self._last_echo_rms = float(np.sqrt(echo_p))

        # Double-talk detection:
        # User is talking over AAKI when mic/error energy substantially exceeds
        # predicted echo and far-end power alone cannot explain it.
        inst_erle = mic_p / err_p
        double_talk = (
            far_p > 1e-4
            and err_p > max(0.0008, echo_p * 1.9, mic_p * 0.55)
            and inst_erle < 1.35
        )
        # Allow fast initial convergence before filter has learned anything
        if float(np.max(np.abs(self._W))) < 0.05:
            double_talk = False
        self._last_double_talk = double_talk

        if not double_talk:
            self._erle_ema = 0.85 * self._erle_ema + 0.15 * max(1.0, inst_erle)
            # Update per-bin far-end power estimate
            x_pow = (X.real * X.real + X.imag * X.imag).astype(np.float32)
            self._power = 0.90 * self._power + 0.10 * x_pow

            # Pad error to FFT length (overlap-save gradient)
            e_pad = np.zeros(fft_n, dtype=np.float32)
            e_pad[-b:] = e
            E = np.fft.rfft(e_pad, n=fft_n)

            # Normalized frequency-domain gradient step
            step = self._mu / (self._power + 1e-3)
            grad_spec = np.conj(X) * E * step
            grad_time = np.fft.irfft(grad_spec, n=fft_n)
            # Constrain filter impulse response length (kills wrap-around aliasing)
            grad_time[self._filter_len :] = 0.0
            self._W += np.fft.rfft(grad_time, n=fft_n)

            # Mild residual echo suppression (NLP) when error looks like speaker bleed
            if far_p > 1e-4 and err_p < max(echo_p * 1.4, far_p * 0.9):
                ratio = err_p / (mic_p + 1e-8)
                gain = float(np.clip(ratio * 0.55, 0.12, 0.85))
                e = e * gain

        return np.clip(e, -1.0, 1.0).astype(np.float32)

    def process(self, mic_int16: np.ndarray) -> np.ndarray:
        """Cancel far-end speaker echo from a mono int16 mic chunk."""
        if mic_int16 is None or mic_int16.size == 0:
            return mic_int16
        raw = mic_int16[:, 0] if mic_int16.ndim > 1 else mic_int16
        mic_f = raw.astype(np.float32) / 32768.0
        with self._lock:
            buf = np.concatenate((self._mic_rem, mic_f)) if self._mic_rem.size else mic_f
            b = self._block
            n_blocks = buf.size // b
            if n_blocks == 0:
                self._mic_rem = buf
                return np.zeros_like(mic_int16)
            out_parts = [self._process_block(buf[i * b : (i + 1) * b]) for i in range(n_blocks)]
            self._mic_rem = buf[n_blocks * b :].copy()
            out_f = np.concatenate(out_parts)
        # Preserve exact input shape
        out_i16 = np.clip(out_f * 32767.0, -32768.0, 32767.0).astype(np.int16)
        if out_i16.size < raw.size:
            out_i16 = np.pad(out_i16, (0, raw.size - out_i16.size))
        elif out_i16.size > raw.size:
            out_i16 = out_i16[: raw.size]
        return out_i16.reshape(mic_int16.shape)
