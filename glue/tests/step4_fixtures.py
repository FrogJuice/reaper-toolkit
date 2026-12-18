"""Step 4 (CONTRIB) test fixtures: stereo 48 kHz float WAVs in build/step4/fixtures.

- sine_1k.wav: 1 kHz sine, amplitude 0.25 (-12 dBFS peak, mean square 0.03125), 12 s
- noise.wav: white noise, independent L/R, RMS -20 dBFS, 12 s (seed 1)
- band_XX.wav: sine at the centre of 1/3-octave band XX (0..30), amplitude 0.25, 25 s
- noise_K.wav: white noise like noise.wav with seed 100+K, RMS -30 dBFS, 25 s
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import soundfile as sf

FS = 48000
NB = 31


def band_centre(b: int) -> float:
    return 1000.0 * 2.0 ** ((b - 17) / 3.0)


def sine(freq: float, amp: float, sec: float) -> np.ndarray:
    t = np.arange(int(sec * FS)) / FS
    x = amp * np.sin(2 * np.pi * freq * t)
    return np.stack([x, x], axis=1).astype(np.float32)


def noise(seed: int, rms_db: float, sec: float) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((int(sec * FS), 2))
    x *= 10 ** (rms_db / 20) / np.sqrt(np.mean(x**2, axis=0))
    return x.astype(np.float32)


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    sf.write(out / "sine_1k.wav", sine(1000.0, 0.25, 12), FS, subtype="FLOAT")
    sf.write(out / "noise.wav", noise(1, -20.0, 12), FS, subtype="FLOAT")
    for b in range(NB):
        f = band_centre(b)
        sf.write(out / f"band_{b:02d}.wav", sine(f, 0.25, 25), FS, subtype="FLOAT")
    for k in range(10):
        sf.write(out / f"noise_{k}.wav", noise(100 + k, -30.0, 25), FS, subtype="FLOAT")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
