"""Step 7 (GLUE read-only) test project material, everything at 100 BPM, items at project time 0.

Audio (48 kHz WAV + truth, same generators and planting rules as Step 5):
  lead.wav   synth lead (seed 4)             pitch + timing planted
  bass.wav   saw bass (seed 5)               pitch + timing planted
  drums.wav  kit (seed 6)                    timing planted
  pad.wav    polyphonic chords (seed 8)      timing planted; ONE voice detuned 28-45 c in ~30% of chords
MIDI: Step 6's lead/bass/keys .mid (E minor, planted off-grid / out-of-key / clashes).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step5_fixtures as s5  # noqa: E402
import step6_fixtures as s6  # noqa: E402

BPM = 100.0
FS = s5.FS


def pad(seed: int) -> tuple[np.ndarray, dict]:
    rng = np.random.default_rng(seed * 13 + 1)
    six = 60.0 / BPM / 4
    n_ch = 24
    y = np.zeros(int((n_ch * 8 * six + 4) * FS))
    toff, tpl = s5.timing_offsets(rng, n_ch)
    shapes = [[0, 4, 7], [0, 3, 7], [0, 4, 7, 11], [0, 3, 7, 10]]
    events = []
    for i in range(n_ch):
        t_grid = (4 + i * 8) * six
        t_act = t_grid + toff[i] / 1000.0
        root = int(rng.integers(48, 58))
        shape = shapes[int(rng.integers(len(shapes)))]
        planted = rng.random() < 0.3
        voice = int(rng.integers(len(shape))) if planted else -1
        big = float(rng.uniform(28, 45) * rng.choice([-1, 1]))
        dur = 8 * six * 0.85
        n = int(dur * FS)
        x = np.zeros(n)
        cents_list = []
        for vi, iv in enumerate(shape):
            c = big if vi == voice else float(rng.uniform(-5, 5))
            cents_list.append(c)
            f = np.full(n, s5.midi_hz(root + iv) * 2 ** (c / 1200))
            x += s5.harmonic_tone(f, [1.0 / k for k in range(1, 9)])
        x *= s5.env_adsr(n, 0.005, 0.03, 0.5)
        x *= 0.3 / np.max(np.abs(x))
        s = int(round(t_act * FS))
        y[s:s + n] += x
        events.append({"i": i, "t_grid": t_grid, "t_actual": t_act, "dur": dur, "timing_ms": float(toff[i]),
                       "timing_planted": bool(tpl[i]), "pitch_planted": planted,
                       "cents": big if planted else 0.0, "voice_midi": root + shape[voice] if planted else None,
                       "chord": [root + iv for iv in shape], "voice_cents": cents_list})
    y += np.random.default_rng(seed).normal(0, 10 ** (-75 / 20), len(y))
    return y, {"bpm": BPM, "grid_per_quarter": 4, "pitched": True, "poly": True, "events": events}


def build(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    cases = {
        "lead": s5.melodic("lead", 4, BPM, 48, 45, 76, [2, 2, 1, 1, 2, 4, 2, 2], "lead"),
        "bass": s5.melodic("bass", 5, BPM, 36, 33, 52, [2, 2, 4, 2, 2, 4], "bass"),
        "drums": s5.drums(6, BPM),
        "pad": pad(8),
    }
    meta = {}
    for name, (y, truth) in cases.items():
        truth.update({"name": name, "sample_rate": FS, "duration_s": len(y) / FS})
        sf.write(out / f"{name}.wav", np.stack([y, y], axis=1).astype(np.float32), FS, subtype="FLOAT")
        (out / f"{name}.truth.json").write_text(json.dumps(truth, indent=1))
        meta[name] = {"planted_pitch": sum(e.get("pitch_planted", False) for e in truth["events"]),
                      "planted_timing": sum(e["timing_planted"] for e in truth["events"])}
    s6.build(out / "midi")
    return meta


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "build" / "step7" / "fixtures"
    print(build(out))
