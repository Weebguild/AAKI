"""Interactive real-mic calibration test for AAKI's sherpa-onnx wake-word detector.

Run with:
  .\\.venv\\Scripts\\python.exe calibrate_wake.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aaki.wakeword import _SherpaWakeDetector  # noqa: E402


def main() -> None:
    sr = 16000
    block = int(sr * 0.1)  # 100 ms
    det = _SherpaWakeDetector()

    print("=== AAKI Wake-Word Live Calibration ===")
    print("Phase 1 (10s): Stay quiet / normal room noise (checks false wakes).")
    false_hits: list[str] = []
    with sd.InputStream(samplerate=sr, channels=1, dtype="int16", blocksize=block) as stream:
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10.0:
            data, _ = stream.read(block)
            hit = det.feed_int16(data, sr)
            if hit:
                false_hits.append(hit)
                print(f"  [FALSE HIT] {hit} at {time.monotonic()-t0:.1f}s")
        print(f"Phase 1 done: {len(false_hits)} false trigger(s) in 10s.\n")

        print("Phase 2 (15s): Say 'Aki' / 'Hey Aki' naturally 5 times (pause ~2s between).")
        hits: list[tuple[float, str, float]] = []
        last_hit = 0.0
        t1 = time.monotonic()
        while time.monotonic() - t1 < 15.0:
            data, _ = stream.read(block)
            arr = data[:, 0].astype(np.float32)
            rms = float(np.sqrt(np.mean(arr * arr)))
            hit = det.feed_int16(data, sr)
            now = time.monotonic()
            if hit and (now - last_hit) >= 0.8:
                last_hit = now
                hits.append((now - t1, hit, rms))
                print(f"  [HIT #{len(hits)}] {hit:12s} at {now-t1:4.1f}s  (rms={rms:.0f})")

    print(f"\n=== RESULT ===")
    print(f"False wakes (10s quiet): {len(false_hits)}")
    print(f"Real wakes  (5 tries):   {len(hits)}/5")


if __name__ == "__main__":
    main()
