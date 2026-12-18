"""Generate shared analysis test vectors (32-bit float WAV) + manifest.json with expected values.

EBU cases are SYNTHESIZED from the published descriptions in EBU Tech 3341 / 3342
(1 kHz sine sequences). They are not the official EBU files.
Deterministic: fixed seeds. Run:  python generate.py [outdir]
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "generated"
OUT.mkdir(parents=True, exist_ok=True)
manifest = []


def sine(fs, f, dbfs, secs, phase=0.0):
    n = int(round(fs * secs))
    return 10 ** (dbfs / 20) * np.sin(2 * np.pi * f * np.arange(n) / fs + phase)


def write(name, x, fs, expect, note=""):
    x = np.atleast_2d(x).astype(np.float32)
    sf.write(OUT / f"{name}.wav", x.T, fs, subtype="FLOAT")
    manifest.append({"name": name, "file": f"{name}.wav", "fs": fs, "channels": x.shape[0],
                     "expect": expect, "note": note})


def stereo(m):
    return np.stack([m, m])


def pink(fs, secs, seed, rms_db=-20.0):
    rng = np.random.default_rng(seed)
    n = int(fs * secs)
    X = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / fs)
    shape = np.zeros_like(f)
    shape[1:] = 1 / np.sqrt(f[1:])
    shape[f < 10] = 0
    y = np.fft.irfft(X * shape, n)
    return y * (10 ** (rms_db / 20) / np.sqrt(np.mean(y ** 2)))


fs = 48000
# ---- EBU Tech 3341 (loudness), stereo 1 kHz, levels are sine peak dBFS
ebu3341 = {
    "ebu3341_1": [(-23, 20)],
    "ebu3341_2": [(-33, 20)],
    "ebu3341_3": [(-36, 10), (-23, 60), (-36, 10)],
    "ebu3341_4": [(-72, 10), (-36, 10), (-23, 60), (-36, 10), (-72, 10)],
    "ebu3341_5": [(-26, 20), (-20, 20.1), (-26, 20)],
}
for name, seq in ebu3341.items():
    m = np.concatenate([sine(fs, 1000, d, s) for d, s in seq])
    exp_i = -33.0 if name == "ebu3341_2" else -23.0
    write(name, stereo(m), fs, {"integrated_lufs": [exp_i, 0.1]}, "EBU Tech 3341 synthesized; spec tolerance ±0.1 LU")

# ---- EBU Tech 3342 (LRA)
ebu3342 = {
    "ebu3342_1": ([(-20, 20), (-30, 20)], 10),
    "ebu3342_2": ([(-20, 20), (-15, 20)], 5),
    "ebu3342_3": ([(-40, 20), (-20, 20)], 20),
    "ebu3342_4": ([(-50, 20), (-35, 20), (-20, 20), (-35, 20), (-50, 20)], 15),
}
for name, (seq, lra) in ebu3342.items():
    m = np.concatenate([sine(fs, 1000, d, s) for d, s in seq])
    write(name, stereo(m), fs, {"lra_lu": [lra, 1.0]}, "EBU Tech 3342 synthesized; spec tolerance ±1 LU")

# ---- true peak
write("tp_12k_45deg", stereo(sine(fs, 12000, -6.0206, 5, phase=math.pi / 4)), fs,
      {"true_peak_dbtp": [-6.0206, [-0.4, 0.2]], "sample_peak_dbfs": [-9.031, 0.01]},
      "fs/4 sine, 45° phase: samples miss the crest by 3.01 dB; EBU-style TP tolerance -0.4/+0.2")
write("tp_1k_m1", stereo(sine(fs, 1000, -1.0, 5)), fs, {"true_peak_dbtp": [-1.0, 0.05]})
write("tp_997_44k_m1", stereo(sine(44100, 997, -1.0, 5)), 44100, {"true_peak_dbtp": [-1.0, 0.05]})

# ---- sines: band level and width
write("sine_100_m12", stereo(sine(fs, 100, -12, 10)), fs,
      {"band": {"hz": 100.0, "power_db": [-15.01, 0.1], "width": [0.0, 1e-6]}})
write("sine_1k_antiphase_m12", np.stack([sine(fs, 1000, -12, 10), -sine(fs, 1000, -12, 10)]), fs,
      {"band": {"hz": 1000.0, "power_db": [-15.01, 0.1], "width": [1.0, 1e-6]}})
write("sine_10k_m12", stereo(sine(fs, 10079.37, -12, 10)), fs,
      {"band": {"hz": 10079.37, "power_db": [-15.01, 0.1], "width": [0.0, 1e-6]}})
write("sine_1k_monofile_m20", sine(fs, 1000, -20, 10), fs,
      {"band": {"hz": 1000.0, "power_db": [-23.01, 0.1]}, "integrated_lufs": [-23.0, 0.1]},
      "1-channel file: BS.1770 mono = single channel weight 1")

# ---- pink noise: equal power per fractional-octave band, uncorrelated stereo
for f_s in (48000, 44100):
    L, R = pink(f_s, 30, 1), pink(f_s, 30, 2)
    write(f"pink_stereo_{f_s // 1000}k", np.stack([L, R]), f_s,
          {"pink_flat": {"from_hz": 40, "to_hz": 16000, "max_dev_db": 1.0}, "width_all": [0.5, 0.05]},
          "independent pink noise per channel, -20 dBFS RMS")

# ---- silence
write("silence_10s", np.zeros((2, fs * 10)), fs, {"integrated_lufs": [None, 0], "frames": 0})

(OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
print(f"wrote {len(manifest)} vectors to {OUT}")
