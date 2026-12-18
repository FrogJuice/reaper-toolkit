"""Step 5 (FLAG audio) synthetic fixtures with known planted errors.

Writes <out>/<name>.wav (48 kHz stereo float, L = R) and <name>.truth.json for each case and seed.
Every note/hit starts at a 1/16-note grid position plus a timing offset:
  - planted timing errors: |offset| uniform in [20, 45] ms, random sign (about 20% of events)
  - everything else: |offset| <= 3 ms (should NOT be flagged at the 15 ms default)
Pitched notes get a detune from the nearest equal-tempered note (A4 = 440 Hz):
  - planted pitch errors: |detune| uniform in [28, 45] cents, random sign (about 20% of notes)
  - everything else: |detune| <= 8 cents (should NOT be flagged at the 20 cent default)
Detunes stay under 50 cents so the nearest note is unambiguous.

Cases:
  lead    120 BPM, harmonic synth lead, MIDI 45-76, some notes with vibrato
  bass    100 BPM, filtered saw bass, MIDI 33-52 (55-165 Hz)
  vocal   90 BPM, formant "vocal": vibrato on most notes, pitch scoop into each note, breath noise
  drums   110 BPM, kick/snare/hat/tom kit with overlapping tails (timing only; no pitch truth)
  chords  100 BPM, 3-4 note chords (polyphonic: should be labelled low confidence)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

FS = 48000
SEEDS = (1, 2, 3)


def midi_hz(m: float) -> float:
    return 440.0 * 2.0 ** ((m - 69.0) / 12.0)


def env_adsr(n: int, attack: float, release: float, decay_tau: float | None = None) -> np.ndarray:
    t = np.arange(n) / FS
    e = np.minimum(1.0, t / attack) if attack > 0 else np.ones(n)
    if decay_tau:
        e = e * (0.35 + 0.65 * np.exp(-t / decay_tau))
    r = int(release * FS)
    if r > 0 and n > r:
        e[-r:] *= np.linspace(1.0, 0.0, r)
    return e


def harmonic_tone(freq_curve: np.ndarray, amps: list[float]) -> np.ndarray:
    phase = 2 * np.pi * np.cumsum(freq_curve) / FS
    out = np.zeros_like(freq_curve)
    for k, a in enumerate(amps, start=1):
        mask = k * freq_curve < 0.45 * FS
        out += a * np.sin(k * phase) * mask
    return out


def timing_offsets(rng: np.random.Generator, n: int) -> tuple[np.ndarray, np.ndarray]:
    planted = rng.random(n) < 0.2
    off = rng.uniform(-3, 3, n)
    big = rng.uniform(20, 45, n) * rng.choice([-1, 1], n)
    off[planted] = big[planted]
    return off, planted


def pitch_detunes(rng: np.random.Generator, n: int) -> tuple[np.ndarray, np.ndarray]:
    planted = rng.random(n) < 0.2
    det = rng.uniform(-8, 8, n)
    big = rng.uniform(28, 45, n) * rng.choice([-1, 1], n)
    det[planted] = big[planted]
    return det, planted


def melodic(name: str, seed: int, bpm: float, n_notes: int, midi_lo: int, midi_hi: int, slots: list[int],
            timbre: str) -> tuple[np.ndarray, dict]:
    rng = np.random.default_rng(seed * 1000 + {"lead": 11, "bass": 22, "vocal": 33}[name])
    six = 60.0 / bpm / 4  # 1/16 note in seconds
    total = 1.0 + sum(slots[i % len(slots)] for i in range(n_notes)) * six + 1.0
    y = np.zeros(int(total * FS) + FS)
    toff, tpl = timing_offsets(rng, n_notes)
    det, ppl = pitch_detunes(rng, n_notes)
    events = []
    grid_pos = 4  # start on beat 2 (1 s at 240 BPM-equivalent; keeps a lead-in)
    for i in range(n_notes):
        slot = slots[i % len(slots)]
        t_grid = grid_pos * six
        grid_pos += slot
        t_act = t_grid + toff[i] / 1000.0
        midi = int(rng.integers(midi_lo, midi_hi + 1))
        target = midi + det[i] / 100.0
        dur = slot * six * (0.82 if timbre != "vocal" else 0.9)
        n = int(dur * FS)
        t = np.arange(n) / FS
        cents = np.full(n, det[i])
        if timbre == "vocal" or (timbre == "lead" and rng.random() < 0.3):
            depth = rng.uniform(15, 30) if timbre == "vocal" else rng.uniform(10, 25)
            rate = rng.uniform(5.0, 6.5)
            onset_v = np.clip((t - 0.12) / 0.1, 0, 1)
            cents = cents + depth * onset_v * np.sin(2 * np.pi * rate * t + rng.uniform(0, 6.28))
        if timbre == "vocal":
            cents = cents - 60.0 * np.exp(-t / 0.025)  # scoop up into the note
        f = midi_hz(midi) * 2.0 ** (cents / 1200.0)
        if timbre == "lead":
            tilt = rng.uniform(0.7, 1.0)
            amps = [tilt ** k / k for k in range(1, 11)]
            x = harmonic_tone(f, amps) * env_adsr(n, 0.006, 0.015, 0.4)
        elif timbre == "bass":
            amps = [1.0 / k * np.exp(-k / 6.0) for k in range(1, 25)]
            x = harmonic_tone(f, amps) * env_adsr(n, 0.004, 0.02, 0.25)
        else:  # vocal: harmonics shaped by two formants
            f0 = midi_hz(midi)
            amps = []
            for k in range(1, 30):
                h = k * f0
                g = np.exp(-((h - 700) / 250) ** 2) + 0.6 * np.exp(-((h - 1200) / 300) ** 2) + 0.3 * np.exp(-((h - 2600) / 400) ** 2)
                amps.append((0.25 + g) / k ** 0.5)
            x = harmonic_tone(f, amps) * env_adsr(n, 0.03, 0.03)
            x += rng.normal(0, 1, n) * 0.004 * env_adsr(n, 0.01, 0.02)
        x *= 0.3 / (np.max(np.abs(x)) + 1e-9)
        s = int(round(t_act * FS))
        y[s:s + n] += x
        events.append({"i": i, "t_grid": t_grid, "t_actual": t_act, "dur": dur, "timing_ms": float(toff[i]),
                       "timing_planted": bool(tpl[i]), "midi": midi, "cents": float(det[i]),
                       "pitch_planted": bool(ppl[i]), "target_midi": float(target)})
    y += np.random.default_rng(seed).normal(0, 10 ** (-75 / 20), len(y))
    return y, {"bpm": bpm, "grid_per_quarter": 4, "pitched": True, "poly": False, "events": events}


def drums(seed: int, bpm: float = 110.0) -> tuple[np.ndarray, dict]:
    rng = np.random.default_rng(seed * 77 + 5)
    pass  # bpm is a parameter (default 110, as in Step 5)
    six = 60.0 / bpm / 4
    n_steps = 128
    y = np.zeros(int((n_steps * six + 3) * FS))
    events = []
    noise = np.random.default_rng(seed + 50)
    step_events = []
    for st in range(n_steps):
        if st % 8 == 0:
            kind = "kick"
        elif st % 8 == 4:
            kind = "snare"
        elif st % 2 == 0:
            kind = "hat"
        elif rng.random() < 0.45:
            kind = rng.choice(["hat", "tom", "kick"])
        else:
            continue
        step_events.append((st, str(kind)))
    toff, tpl = timing_offsets(rng, len(step_events))
    for i, (st, kind) in enumerate(step_events):
        t_grid = (8 + st) * six  # two-beat lead-in
        t_act = t_grid + toff[i] / 1000.0
        n = int(0.5 * FS)
        t = np.arange(n) / FS
        if kind == "kick":
            f = 50 + 100 * np.exp(-t / 0.03)
            x = np.sin(2 * np.pi * np.cumsum(f) / FS) * np.exp(-t / 0.12)
            x[:96] += noise.normal(0, 0.3, 96) * np.linspace(1, 0, 96)
            x *= 0.8
        elif kind == "snare":
            x = noise.normal(0, 1, n) * np.exp(-t / 0.07) * 0.35 + np.sin(2 * np.pi * 190 * t) * np.exp(-t / 0.05) * 0.4
        elif kind == "hat":
            w = noise.normal(0, 1, n)
            w = np.diff(np.concatenate([[0.0], w]))
            x = w * np.exp(-t / 0.025) * 0.12
        else:
            f = rng.choice([110.0, 147.0])
            x = np.sin(2 * np.pi * f * t) * np.exp(-t / 0.18) * 0.6
            x[:48] += noise.normal(0, 0.2, 48)
        s = int(round(t_act * FS))
        y[s:s + n] += x
        events.append({"i": i, "t_grid": t_grid, "t_actual": t_act, "dur": 0.1, "timing_ms": float(toff[i]),
                       "timing_planted": bool(tpl[i]), "kind": kind, "pitch_planted": False})
    y *= 0.7 / np.max(np.abs(y))
    y += np.random.default_rng(seed).normal(0, 10 ** (-75 / 20), len(y))
    return y, {"bpm": bpm, "grid_per_quarter": 4, "pitched": False, "poly": False, "events": events}


def chords(seed: int) -> tuple[np.ndarray, dict]:
    rng = np.random.default_rng(seed * 31 + 9)
    bpm = 100.0
    six = 60.0 / bpm / 4
    n_ch = 32
    y = np.zeros(int((n_ch * 8 * six + 4) * FS))
    toff, tpl = timing_offsets(rng, n_ch)
    events = []
    shapes = [[0, 4, 7], [0, 3, 7], [0, 4, 7, 11], [0, 3, 7, 10], [0, 5, 7]]
    for i in range(n_ch):
        t_grid = (4 + i * 8) * six
        t_act = t_grid + toff[i] / 1000.0
        root = int(rng.integers(48, 60))
        shape = shapes[int(rng.integers(len(shapes)))]
        dur = 8 * six * 0.85
        n = int(dur * FS)
        x = np.zeros(n)
        for iv in shape:
            f = np.full(n, midi_hz(root + iv) * 2 ** (rng.uniform(-5, 5) / 1200))
            x += harmonic_tone(f, [1.0 / k for k in range(1, 9)])
        x *= env_adsr(n, 0.005, 0.03, 0.5)
        x *= 0.3 / np.max(np.abs(x))
        s = int(round(t_act * FS))
        y[s:s + n] += x
        events.append({"i": i, "t_grid": t_grid, "t_actual": t_act, "dur": dur, "timing_ms": float(toff[i]),
                       "timing_planted": bool(tpl[i]), "chord": [root + iv for iv in shape], "pitch_planted": False})
    y += np.random.default_rng(seed).normal(0, 10 ** (-75 / 20), len(y))
    return y, {"bpm": bpm, "grid_per_quarter": 4, "pitched": False, "poly": True, "events": events}


def build(out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for seed in SEEDS:
        cases = {
            "lead": lambda s: melodic("lead", s, 120.0, 64, 45, 76, [2, 2, 1, 1, 2, 4, 2, 2], "lead"),
            "bass": lambda s: melodic("bass", s, 100.0, 48, 33, 52, [2, 2, 4, 2, 2, 4], "bass"),
            "vocal": lambda s: melodic("vocal", s, 90.0, 40, 55, 74, [2, 2, 4, 2, 3, 3], "vocal"),
            "drums": drums,
            "chords": chords,
        }
        for case, fn in cases.items():
            y, truth = fn(seed)
            name = f"{case}_s{seed}"
            truth.update({"name": name, "case": case, "seed": seed, "sample_rate": FS,
                          "duration_s": len(y) / FS})
            sf.write(out / f"{name}.wav", np.stack([y, y], axis=1).astype(np.float32), FS, subtype="FLOAT")
            (out / f"{name}.truth.json").write_text(json.dumps(truth, indent=1))
            names.append(name)
    return names


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "build" / "step5" / "fixtures"
    for n in build(out):
        print(n)
