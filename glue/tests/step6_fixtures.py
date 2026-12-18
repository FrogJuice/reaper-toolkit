"""Step 6 (FLAG MIDI) fixtures: three MIDI files in E minor at 100 BPM (8 bars) with planted errors.

  keys.mid  one triad per bar: Em C G D Em Am B Em (B major = harmonic minor V, D# is in key)
  bass.mid  chord roots, quarter notes
  lead.mid  eighth notes on chord tones, 0.45 QN long
Planted (truth.json):
  - off-grid: 8 lead + 4 bass notes moved 20-45 ms early/late. Another 10 notes moved <= 3 ms (must NOT flag
    at 15 ms; MIDI timing is exact, so this is a pure threshold test).
  - out-of-key: 5 lead notes changed to F / G# / A# / C# (chosen so they make no semitone clash).
  - clashes: 5 lead notes held 1 QN on an in-key pitch a semitone (or minor 9th) from a sounding chord tone.
    Expected: one clash flag on the lead note and one on the keys note.
Positions are in quarter notes (QN); time = QN * 0.6 s at 100 BPM.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tk_glue.midi_analysis import write_mid  # noqa: E402

BPM = 100.0
CHORDS = [[64, 67, 71], [60, 64, 67], [67, 71, 74], [62, 66, 69], [64, 67, 71], [57, 60, 64], [59, 63, 66], [64, 67, 71]]
ROOTS = [40, 36, 43, 38, 40, 45, 47, 40]


def semitone_clash(p: int, sounding: list[int]) -> bool:
    return any(abs(p - q) in (1, 13, 25) for q in sounding)


def build(out: Path, seed: int = 7) -> dict:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    ms_to_qn = BPM / 60000.0
    keys = [(b * 4.0, b * 4.0 + 4.0, p, 80) for b, ch in enumerate(CHORDS) for p in ch]
    bass, lead, truth = [], [], {"bpm": BPM, "key": "E minor", "planted": []}
    for b, r in enumerate(ROOTS):
        for q in range(4):
            bass.append([b * 4.0 + q, b * 4.0 + q + 0.9, r, 90])
    slots = []
    for b in range(8):
        for e in range(8):
            slots.append((b, b * 4.0 + e * 0.5))
    # choose which lead slots get which treatment (disjoint)
    idx = list(range(len(slots)))
    rng.shuffle(idx)
    off_lead, ook, clash, tiny = idx[:8], idx[8:13], idx[13:18], idx[18:24]
    for i, (b, qn) in enumerate(slots):
        sounding = CHORDS[b] + [ROOTS[b]]
        pitch = rng.choice(CHORDS[b]) + 12
        dur = 0.45
        if i in ook:
            cands = [p for p in range(72, 88) if p % 12 in (5, 8, 10, 1) and not semitone_clash(p, sounding)]
            if not cands:
                continue
            pitch = rng.choice(cands)
            truth["planted"].append({"type": "out_of_key", "track": "Lead", "qn": qn, "pitch": pitch})
        if i in clash:
            # in-key pitch a semitone / minor 9th from a chord tone; held 1 QN (within the bar)
            dur = 1.0 if (qn % 4) <= 3.0 else 0.45
            cands = [p for p in range(64, 92) if p % 12 in (4, 6, 7, 9, 11, 0, 2) and semitone_clash(p, CHORDS[b]) and not semitone_clash(p, [ROOTS[b]])
                     and (p % 12) not in (11,)]
            pitch = rng.choice(cands)
            partners = [q for q in CHORDS[b] if abs(pitch - q) in (1, 13, 25)]
            truth["planted"].append({"type": "clash", "track": "Lead", "qn": qn, "pitch": pitch,
                                     "partners": partners, "bar": b})
        start = qn
        if i in off_lead:
            ms = rng.uniform(20, 45) * rng.choice([-1, 1])
            start = qn + ms * ms_to_qn
            truth["planted"].append({"type": "timing", "track": "Lead", "qn": qn, "ms": ms})
        elif i in tiny:
            start = qn + rng.uniform(-3, 3) * ms_to_qn
        lead.append([max(0.0, start), max(0.0, start) + dur, pitch, 96])
    planted_bass = rng.sample(range(len(bass)), 4)
    for j in planted_bass:
        ms = rng.uniform(20, 45) * rng.choice([-1, 1])
        qn = bass[j][0]
        bass[j][0] += ms * ms_to_qn
        bass[j][1] += ms * ms_to_qn
        truth["planted"].append({"type": "timing", "track": "Bass", "qn": qn, "ms": ms})
    for j in rng.sample([k for k in range(len(bass)) if k not in planted_bass], 4):
        bass[j][0] += rng.uniform(-3, 3) * ms_to_qn
    bass = [tuple(x) for x in bass]
    lead = [tuple(x) for x in lead]
    write_mid(out / "lead.mid", lead, name="Lead")
    write_mid(out / "bass.mid", bass, name="Bass")
    write_mid(out / "keys.mid", keys, name="Keys")
    truth["tracks"] = {"Lead": "lead.mid", "Bass": "bass.mid", "Keys": "keys.mid"}
    (out / "truth.json").write_text(json.dumps(truth, indent=1))
    return truth


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "build" / "step6" / "fixtures"
    t = build(out)
    from collections import Counter
    print(Counter((p["type"], p["track"]) for p in t["planted"]))
