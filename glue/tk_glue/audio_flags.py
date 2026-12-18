"""GLUE audio analysis of one rendered stem (Step 7): pitch and timing flags.

- Onsets and note segmentation: tk_flag_cli, the same C++ core as the FLAG plugin (tested in Step 5).
- Monophonic pitch: librosa's pYIN (full pYIN, including the HMM/Viterbi stage the plugin doesn't have),
  measured over the stable part of each note.
- Polyphonic material: Basic Pitch (Spotify, ONNX model, run with onnxruntime) transcribes the notes; each note's
  pitch is then measured precisely from the spectrum (zero-padded FFT, parabolic peak interpolation), because
  Basic Pitch's own pitch-bend output is too coarse (1/3 semitone) for 20-cent flags.
- Timing on polyphonic material: energy onsets confirmed by a Basic Pitch note onset get normal confidence
  (the plugin alone has to mark them low-confidence).
Times returned are seconds within the stem (= project time when the stem is rendered from project start).
"""
from __future__ import annotations

import json
import logging
import math
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "build" / "plugins-release" / "flag" / "tk_flag_cli.exe"


@dataclass
class AudioFlag:
    type: str              # pitch / timing
    t0: float
    t1: float
    value: float           # cents or ms
    unit: str
    confidence: float
    source: str            # audio_mono / audio_poly
    detail: dict = field(default_factory=dict)
    onset_t: float = 0.0   # timing: the onset time


def midi_hz(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def run_cli(wav: Path, bpm: float = 120.0) -> dict:
    if not CLI.exists():
        raise FileNotFoundError(f"{CLI} missing: run scripts/build-plugins.ps1")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "r.json"
        subprocess.run([str(CLI), str(wav), "--bpm", str(bpm), "--out", str(out)], check=True, capture_output=True)
        return json.loads(out.read_text())


def basic_pitch_notes(wav: Path) -> list[tuple[float, float, int, float]]:
    """(start_s, end_s, midi, amplitude) via Basic Pitch's ONNX model."""
    logging.disable(logging.WARNING)
    from basic_pitch import ICASSP_2022_MODEL_PATH, inference  # heavy import: only when needed
    _, _, notes = inference.predict(str(wav), ICASSP_2022_MODEL_PATH)
    logging.disable(logging.NOTSET)
    return sorted((float(s), float(e), int(p), float(a)) for s, e, p, a, *_ in notes)


def polyphony(notes: list[tuple[float, float, int, float]], min_amp: float = 0.3) -> float:
    """Fraction of sounding time (10 ms grid) with >= 2 simultaneous notes, ignoring octave doubles."""
    if not notes:
        return 0.0
    end = max(n[1] for n in notes)
    grid = np.zeros((int(end * 100) + 1, 128), bool)
    for s, e, p, a in notes:
        if a >= min_amp and e - s >= 0.1:
            grid[int(s * 100):int(e * 100), p] = True
    pcs = np.zeros((grid.shape[0], 12), bool)
    for p in range(128):
        pcs[:, p % 12] |= grid[:, p]
    n = pcs.sum(axis=1)
    sounding = n >= 1
    return float((n >= 2).sum() / sounding.sum()) if sounding.any() else 0.0


def spectral_cents(y: np.ndarray, sr: int, t0: float, t1: float, midi: int) -> tuple[float, float] | None:
    """Measured deviation (cents) of the partial nearest midi_hz(midi) in [t0, t1]; and its prominence (0..1)."""
    a, b = int(t0 * sr), int(t1 * sr)
    seg = y[a:b]
    if len(seg) < int(0.08 * sr):
        return None
    w = seg * np.hanning(len(seg))
    nfft = 1 << int(math.ceil(math.log2(len(seg) * 8)))
    mag = np.abs(np.fft.rfft(w, nfft))
    f = midi_hz(midi)
    lo, hi = int(f * 2 ** (-0.6 / 12) * nfft / sr), int(f * 2 ** (0.6 / 12) * nfft / sr) + 1
    if hi >= len(mag) - 1 or lo < 2:
        return None
    k = lo + int(np.argmax(mag[lo:hi]))
    if k in (lo, hi - 1):
        return None
    la, lb, lc = np.log(mag[k - 1] + 1e-12), np.log(mag[k] + 1e-12), np.log(mag[k + 1] + 1e-12)
    den = la - 2 * lb + lc
    kk = k + (0.5 * (la - lc) / den if den != 0 else 0.0)
    fp = kk * sr / nfft
    prominence = float(mag[k] / (mag.max() + 1e-12))
    return 1200 * math.log2(fp / f), prominence


def analyse_stem(wav: Path, pitch_cents: float = 20, min_conf: float = 0.5) -> dict:
    """Pitch flags and onsets of one stem. Timing deviations need the tempo map, so onsets are returned and
    turned into timing flags by the caller (project.py) via the bridge's times_to_qn."""
    y, sr = sf.read(str(wav), always_2d=True)
    y = y.mean(axis=1)
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    res = {"silent": peak < 1e-4, "pitch": [], "onsets": [], "poly": False}
    if res["silent"]:
        return res
    cli = run_cli(wav)
    bp = basic_pitch_notes(wav)
    poly_bp = polyphony(bp)
    on = cli["onsets"]
    poly_cli = (sum(o["poly"] for o in on) / len(on)) if on else 0.0
    poly = poly_cli > 0.5 or poly_bp > 0.5
    res.update({"poly": poly, "poly_cli": poly_cli, "poly_basic_pitch": poly_bp, "basic_pitch_notes": len(bp),
                "cli_notes": len(cli["notes"])})
    src = "audio_poly" if poly else "audio_mono"

    if not poly:
        import librosa
        hop = 256
        # fmin = G1 exactly: librosa's pitch grid starts at fmin, so this puts the 5-cent grid on equal temperament
        f0, vflag, vprob = librosa.pyin(y.astype(np.float32), fmin=midi_hz(31), fmax=1100, sr=sr, frame_length=2048,
                                        hop_length=hop, resolution=0.05)
        times = librosa.times_like(f0, sr=sr, hop_length=hop)
        for n in cli["notes"]:
            if n.get("percussive"):
                continue
            span = (times >= n["t0"] + 0.03) & (times <= n["t1"] - 0.01)
            sel = span & vflag   # pYIN's Viterbi voicing decision (its raw per-frame probability is low on bass)
            if sel.sum() < 3:
                continue
            m = 69 + 12 * np.log2(f0[sel] / 440.0)
            med = float(np.median(m))
            keep = np.abs(m - med) <= 0.6
            if keep.sum() < 3:
                continue
            med = float(np.median(m[keep]))
            near = int(round(med))
            cents = (med - near) * 100
            method = "pyin"
            # pYIN's pitch states are 5 cents apart: measure the cents from the fundamental's spectral peak instead
            sp = spectral_cents(y, sr, n["t0"] + 0.03, n["t1"] - 0.01, near)
            if sp is not None and sp[1] >= 0.05 and abs(sp[0] - cents) < 15:
                cents, method = sp[0], "pyin+spectral_peak"
            spread = float(np.median(np.abs(m[keep] - med))) * 100
            conf = float(sel.sum() / max(1, span.sum())) * float(keep.mean()) * min(1.0, max(0.2, 1 - spread / 80))
            if abs(cents) > pitch_cents and conf >= min_conf:
                res["pitch"].append(AudioFlag("pitch", n["t0"], n["t1"], cents, "cents", conf, src,
                                              {"expected_note": _name(near), "method": method,
                                               "core_cents": round(n["cents"], 2)}))
    else:
        cand = []
        for s, e, p, a in bp:
            if e - s < 0.25 or a < 0.3:   # chord-note tuning needs a sustained note to measure
                continue
            r = spectral_cents(y, sr, s + 0.05, min(e, s + 0.6), p)
            if r is None or r[1] < 0.05:
                continue
            cents, prom = r
            if abs(cents) > 50:
                continue
            cand.append((s, e, p, cents, min(1.0, a / 0.5) * 0.8))
        # octave ghosts: Basic Pitch often adds the octave of a strong note; keep the lowest of an octave family
        cand.sort(key=lambda c: (round(c[0], 2), c[2]))
        kept = []
        for c in cand:
            # an octave-related note that overlaps a kept one with the same detune is a harmonic ghost
            if any(c[0] < k[1] and k[0] < c[1] and (c[2] - k[2]) % 12 == 0 and c[2] != k[2] and abs(c[3] - k[3]) < 6 for k in kept):
                continue
            # Basic Pitch sometimes splits one held note in two: merge a continuation of the same pitch
            prev = next((j for j, k in enumerate(kept) if k[2] == c[2] and c[0] <= k[1] + 0.1 and abs(c[3] - k[3]) < 4), None)
            if prev is not None:
                k = kept[prev]
                kept[prev] = (k[0], max(k[1], c[1]), k[2], k[3], max(k[4], c[4]))
                continue
            kept.append(c)
        for s, e, p, cents, conf in kept:
            if abs(cents) > pitch_cents and conf >= min_conf:
                res["pitch"].append(AudioFlag("pitch", s, e, cents, "cents", conf, src,
                                              {"expected_note": _name(p), "method": "basic_pitch+spectral_peak"}))
    # onsets (timing flags are built by the caller with the tempo map)
    bp_onsets = np.array([n[0] for n in bp if n[3] >= 0.3]) if bp else np.zeros(0)
    for o in on:
        conf = o["confidence"]
        if poly and len(bp_onsets) and np.min(np.abs(bp_onsets - o["t"])) < 0.04:
            conf = max(conf, 0.8)   # confirmed by the transcription
        res["onsets"].append({"t": o["t"], "confidence": conf, "from_pitch": o.get("from_pitch", False)})
    return res


def _name(p: int) -> str:
    return f"{['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'][p % 12]}{p // 12 - 1}"
