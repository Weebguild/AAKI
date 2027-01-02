"""Interactive real-mic auto-tuner & calibration tool for AAKI's sherpa-onnx wake word.

Features:
  1. Environment sanity checks (active mic name, speaker playback warning, noise floor).
  2. 3-phase capture held in RAM ONLY (never saved to disk):
       - Phase 1 (8s):  Quiet / room baseline
       - Phase 2 (10s): Normal talking WITHOUT saying "Aki" (lookalikes/false-wake test)
       - Phase 3 (5x):  Guided "Say 'Aki' / 'Hey Aki' now" calls with live RMS bar
  3. Exact detection latency tracking (ms from speech peak -> keyword hit).
  4. Instant in-RAM auto-sweep across multiple (score, threshold) profiles.
  5. Optional --apply (or interactive y/N) to write the winning profile to aaki_keywords.txt.

Run with:
  .\\.venv\\Scripts\\python.exe calibrate_wake.py
  .\\.venv\\Scripts\\python.exe calibrate_wake.py --apply
  .\\.venv\\Scripts\\python.exe calibrate_wake.py --selftest
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import sentencepiece as spm
import sherpa_onnx
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aaki.wakeword import _SHERPA_DIR, _SpeakerPeakMeter  # noqa: E402

SR = 16000
BLOCK = int(SR * 0.1)  # 100 ms

BASE_PHRASES = [
    ("AAKI", 0.0, 0.0),
    ("AKI", 0.0, 0.0),
    ("AH KEY", 0.0, 0.0),
    ("AKEY", 0.2, 0.03),
    ("AKEE", 0.2, 0.03),
    ("AHKI", 0.2, 0.03),
    ("HEY AAKI", -0.3, -0.02),
    ("HEY AKI", -0.3, -0.02),
    ("HEY AH KEY", -0.3, -0.02),
    ("OKAY AAKI", -0.3, -0.02),
    ("OKAY AKI", -0.3, -0.02),
    ("OK AAKI", -0.3, -0.02),
    ("OK AKI", -0.3, -0.02),
]

SWEEP_PROFILES = [
    ("strict", 1.8, 0.26),
    ("tight", 2.0, 0.22),
    ("balanced_hi", 2.2, 0.18),
    ("balanced", 2.4, 0.15),
    ("sensitive", 2.6, 0.12),
    ("very_sensitive", 2.9, 0.09),
]


def _bar(rms: float, width: int = 18) -> str:
    lvl = min(1.0, rms / 1400.0)
    fill = int(round(lvl * width))
    return "[" + ("█" * fill) + ("░" * (width - fill)) + "]"


def _build_keywords_text(sp: spm.SentencePieceProcessor, base_score: float, base_thr: float) -> str:
    lines: list[str] = []
    for phrase, ds, dt in BASE_PHRASES:
        sc = max(0.8, round(base_score + ds, 2))
        thr = max(0.05, min(0.55, round(base_thr + dt, 2)))
        toks = sp.encode(phrase, out_type=str)
        lines.append(" ".join(toks) + f" :{sc:.2f} #{thr:.2f} @{phrase.replace(' ', '_')}")
    return "\n".join(lines) + "\n"


def _make_kws(kw_path: Path, base_score: float, base_thr: float) -> sherpa_onnx.KeywordSpotter:
    return sherpa_onnx.KeywordSpotter(
        tokens=str(_SHERPA_DIR / "tokens.txt"),
        encoder=str(_SHERPA_DIR / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        decoder=str(_SHERPA_DIR / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        joiner=str(_SHERPA_DIR / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        num_threads=1,
        max_active_paths=4,
        keywords_file=str(kw_path),
        keywords_score=max(0.8, base_score - 0.3),
        keywords_threshold=max(0.05, base_thr),
        num_trailing_blanks=1,
        provider="cpu",
    )


def _preprocess_chunks(chunks: list[np.ndarray]) -> list[np.ndarray]:
    """Apply the same 80 Hz HPF + gentle AGC used live by AAKI."""
    alpha = 0.969
    px = 0.0
    py = 0.0
    out: list[np.ndarray] = []
    for arr in chunks:
        x = arr.astype(np.float32) / 32768.0
        y = np.empty_like(x)
        for i in range(x.size):
            xi = float(x[i])
            yi = alpha * (py + xi - px)
            y[i] = yi
            px = xi
            py = yi
        rms = float(np.sqrt(np.mean(y * y)))
        if rms > 0.0025:
            gain = min(4.0, max(0.75, 0.06 / rms))
            y = np.clip(y * gain, -0.98, 0.98)
        out.append(y)
    return out


def _eval_profile(
    sp: spm.SentencePieceProcessor,
    name: str,
    base_score: float,
    base_thr: float,
    quiet_f32: list[np.ndarray],
    talk_f32: list[np.ndarray],
    wake_takes: list[tuple[list[np.ndarray], int]],
) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
        tf.write(_build_keywords_text(sp, base_score, base_thr))
        kw_path = Path(tf.name)
    try:
        kws = _make_kws(kw_path, base_score, base_thr)

        def _count_hits(buf: list[np.ndarray]) -> int:
            st = kws.create_stream()
            hits = 0
            for c in buf:
                st.accept_waveform(SR, c)
                while kws.is_ready(st):
                    kws.decode_stream(st)
                    if kws.get_result(st):
                        hits += 1
                        kws.reset_stream(st)
            return hits

        q_false = _count_hits(quiet_f32)
        t_false = _count_hits(talk_f32)

        real_hits = 0
        lats_ms: list[float] = []
        for take, peak_idx in wake_takes:
            st = kws.create_stream()
            hit_idx: int | None = None
            for i, c in enumerate(take):
                st.accept_waveform(SR, c)
                while kws.is_ready(st):
                    kws.decode_stream(st)
                    if kws.get_result(st) and hit_idx is None:
                        hit_idx = i
                        kws.reset_stream(st)
            if hit_idx is not None:
                real_hits += 1
                lats_ms.append(max(0.0, (hit_idx - peak_idx) * 100.0))

        avg_lat = float(np.mean(lats_ms)) if lats_ms else 999.0
        false_total = q_false + t_false
        rank_score = real_hits * 20.0 - t_false * 25.0 - q_false * 40.0 - min(5.0, avg_lat / 100.0)
        return {
            "name": name,
            "score": base_score,
            "thr": base_thr,
            "hits": real_hits,
            "total": len(wake_takes),
            "q_false": q_false,
            "t_false": t_false,
            "false_total": false_total,
            "avg_lat_ms": avg_lat if lats_ms else None,
            "rank": rank_score,
        }
    finally:
        kw_path.unlink(missing_ok=True)


def _record_window(stream: sd.InputStream, seconds: float, label: str, spk: _SpeakerPeakMeter) -> tuple[list[np.ndarray], float]:
    chunks: list[np.ndarray] = []
    rms_vals: list[float] = []
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        data, _ = stream.read(BLOCK)
        arr = data[:, 0].astype(np.int16).copy()
        chunks.append(arr)
        rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
        rms_vals.append(rms)
        rem = max(0.0, seconds - (time.monotonic() - t0))
        spk_warn = " [SPEAKERS ON!]" if spk.peak() >= 0.08 else ""
        print(f"\r  {label} {rem:4.1f}s  {_bar(rms)} rms={rms:5.0f}{spk_warn}   ", end="", flush=True)
    print()
    return chunks, float(np.median(rms_vals)) if rms_vals else 0.0


def _run_selftest() -> None:
    sp = spm.SentencePieceProcessor(model_file=str(_SHERPA_DIR / "bpe.model"))
    rng = np.random.default_rng(7)
    quiet = _preprocess_chunks([np.zeros(BLOCK, dtype=np.int16) for _ in range(20)])
    talk = _preprocess_chunks([(rng.standard_normal(BLOCK) * 280).clip(-32768, 32767).astype(np.int16) for _ in range(20)])
    takes = [(talk[:15], 5) for _ in range(2)]
    res = _eval_profile(sp, "balanced", 2.4, 0.15, quiet, talk, takes)
    print("SELFTEST_OK:", res)
    assert res["q_false"] == 0 and res["t_false"] == 0


def main() -> None:
    parser = argparse.ArgumentParser(description="AAKI sherpa-onnx wake-word auto-tuner")
    parser.add_argument("--apply", action="store_true", help="Automatically write winning profile to aaki_keywords.txt")
    parser.add_argument("--selftest", action="store_true", help="Run non-interactive self-test and exit")
    args = parser.parse_args()

    if args.selftest:
        _run_selftest()
        return

    if not (_SHERPA_DIR / "bpe.model").exists():
        print(f"ERROR: Missing sherpa-onnx model dir: {_SHERPA_DIR}")
        sys.exit(1)

    sp = spm.SentencePieceProcessor(model_file=str(_SHERPA_DIR / "bpe.model"))
    dev_idx = sd.default.device[0]
    dev_info = sd.query_devices(dev_idx)
    spk = _SpeakerPeakMeter()

    print("=== AAKI Wake-Word Live Auto-Tuner ===")
    print(f"Active mic: {dev_info['name']} (index={dev_idx}, rate={int(dev_info['default_samplerate'])} Hz)")
    if spk.peak() >= 0.08:
        print("WARNING: Laptop speakers are currently playing audio — pause videos/music for accurate results!")
    print("Note: All test audio stays in RAM ONLY and is discarded when this script exits.\n")

    try:
        with sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=BLOCK) as stream:
            print("Phase 1/3 — Stay QUIET (8s) for room noise baseline...")
            quiet_raw, noise_med = _record_window(stream, 8.0, "Quiet", spk)
            print(f"  -> Ambient noise median rms = {noise_med:.0f}\n")

            print("Phase 2/3 — Talk NORMALLY for 10s WITHOUT saying 'Aki' (say lookalikes like okay/actually/coffee/key)...")
            talk_raw, talk_med = _record_window(stream, 10.0, "Talk ", spk)
            print(f"  -> Normal speech median rms = {talk_med:.0f}\n")

            print("Phase 3/3 — 5 guided wake calls (3.0s each). Say 'Aki' or 'Hey Aki' naturally!")
            wake_takes_raw: list[tuple[list[np.ndarray], int]] = []
            for k in range(1, 6):
                print(f"  Call {k}/5 — get ready...", flush=True)
                time.sleep(0.6)
                chunks, _ = _record_window(stream, 3.0, f"Call {k}/5", spk)
                rms_list = [float(np.sqrt(np.mean(c.astype(np.float32) ** 2))) for c in chunks]
                peak_idx = int(np.argmax(rms_list)) if rms_list else 0
                wake_takes_raw.append((chunks, peak_idx))
    finally:
        spk.close()

    print("\nRunning instant in-RAM threshold sweep across 6 profiles...")
    quiet_f32 = _preprocess_chunks(quiet_raw)
    talk_f32 = _preprocess_chunks(talk_raw)
    wake_takes_f32 = [(_preprocess_chunks(c), pidx) for c, pidx in wake_takes_raw]

    results = [
        _eval_profile(sp, name, sc, thr, quiet_f32, talk_f32, wake_takes_f32)
        for name, sc, thr in SWEEP_PROFILES
    ]
    results.sort(key=lambda r: -r["rank"])

    print(f"\n{'Profile':<15} {'Score':>5} {'Thr':>5} {'Hits':>6} {'QuietFP':>7} {'TalkFP':>6} {'AvgLat':>8}")
    print("-" * 60)
    for r in results:
        lat_s = f"{r['avg_lat_ms']:.0f}ms" if r["avg_lat_ms"] is not None else "  --"
        print(f"{r['name']:<15} {r['score']:>5.1f} {r['thr']:>5.2f} {r['hits']}/{r['total']:<4} {r['q_false']:>7} {r['t_false']:>6} {lat_s:>8}")

    best = results[0]
    print(f"\nRECOMMENDED: {best['name']} (score={best['score']:.1f}, thr={best['thr']:.2f}) — {best['hits']}/{best['total']} hits, {best['false_total']} false wakes.")

    kw_path = _SHERPA_DIR / "aaki_keywords.txt"
    do_apply = args.apply
    if not do_apply:
        ans = input(f"Apply '{best['name']}' to {kw_path.name}? [y/N]: ").strip().lower()
        do_apply = ans in ("y", "yes")
    if do_apply:
        kw_path.write_text(_build_keywords_text(sp, best["score"], best["thr"]), encoding="utf-8")
        print(f"Applied to {kw_path}! Restart AAKI for it to take effect.")
    else:
        print("No changes written.")


if __name__ == "__main__":
    main()
