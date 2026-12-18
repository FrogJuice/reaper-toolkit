"""Step 3 tests: MASTER v1 engine via tk_master_render (the same MasterEngine the VST3 runs).

Fixtures: a dull, narrow, quiet synthetic "mix" and brighter, wider, louder synthetic references, turned into
profiles with the Step 2 builder. Checks: spectral error drop, width error drop, true-peak ceiling within
0.1 dB, output loudness within 0.5 LU of target, loudness-matched A/B within 0.5 LU, several ceilings and
sample rates, latency-compensated alignment."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import butter, lfilter, sosfilt

from tk_glue.analysis import analyze_file
from tk_glue.profiles.builder import StatsCache, build_profile, save_profile

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "build" / "plugins-release" / "master" / "tk_master_render_artefacts" / "Release" / "tk_master_render.exe"
OUT = ROOT / "build" / "step3"
REPORT = {}


def tool():
    cands = list((ROOT / "build" / "plugins-release").rglob("tk_master_render.exe"))
    assert cands, "build tk_master_render first (scripts/build-plugins.ps1)"
    return cands[0]


def music_like(fs, seconds, seed, tilt_db_per_oct, side_ratio, presence_db=0.0, bass_db=0.0, level=0.1):
    """Noise-based stand-in for a mix: spectral tilt, bass/presence shelves, M/S width, a 120 bpm pulse."""
    rng = np.random.default_rng(seed)
    n = int(fs * seconds)
    f = np.fft.rfftfreq(n, 1 / fs)
    f[0] = 1.0

    def shaped(r):
        X = np.fft.rfft(r.standard_normal(n))
        g_db = tilt_db_per_oct * np.log2(f / 1000.0)
        g_db += bass_db / (1 + (f / 120.0) ** 4) + presence_db * np.exp(-0.5 * (np.log2(f / 3500.0) / 0.6) ** 2)
        g_db[f < 25] -= 24
        return np.fft.irfft(X * 10 ** (g_db / 20), n)
    M = shaped(rng)
    S = shaped(np.random.default_rng(seed + 1000)) * side_ratio
    t = np.arange(n) / fs
    beat = 0.55 + 0.45 * np.exp(-((t % 0.5) / 0.08))             # kick-like pulse for crest/dynamics
    sect = 0.75 + 0.25 * (np.sin(2 * np.pi * t / 16) > 0)          # louder/quieter sections for LRA
    M, S = M * beat * sect, S * beat * sect
    x = np.stack([M + S, M - S], axis=1)
    return (x / np.sqrt(np.mean(x ** 2)) * level).astype(np.float32)


def make_profile(folder, name, refs, fs):
    """Analyze reference audio (stats only) and build a profile with the Step 2 builder."""
    entries = []
    for i, x in enumerate(refs):
        p = folder / f"ref_{name}_{i}.wav"
        sf.write(p, x, fs, subtype="FLOAT")
        st = analyze_file(str(p), source={"kind": "file", "path": str(p), "id": f"ref{i}"})
        entries.append({"format": "tk.stats_cache_entry", "version": 1, "key": f"ref-{name}-{i}",
                        "analyzed_at": "2026-11-20T00:00:00Z", "stats": st})
    prof = build_profile(entries, name, "set" if len(refs) > 1 else "single")
    return save_profile(prof, folder), prof


def loud(x, gain_db):
    """Crude loudening of a reference: gain + soft clip (references are loud, limited masters)."""
    y = x * 10 ** (gain_db / 20)
    return (np.tanh(y * 1.3) / 1.3).astype(np.float32)


@pytest.fixture(scope="module")
def fixtures():
    OUT.mkdir(parents=True, exist_ok=True)
    fs = 48000
    mix = music_like(fs, 40, 1, tilt_db_per_oct=-4.5, side_ratio=0.15, level=0.05)        # dull, narrow, quiet
    sf.write(OUT / "mix_48k.wav", mix, fs, subtype="FLOAT")
    refs = [loud(music_like(fs, 30, 10 + k, tilt_db_per_oct=-2.5, side_ratio=0.45, presence_db=3, bass_db=4, level=0.12), 0)
            for k in range(3)]
    ppath, prof = make_profile(OUT, "Test bright wide", refs, fs)
    hot = [loud(music_like(fs, 30, 20 + k, tilt_db_per_oct=-2.5, side_ratio=0.45, presence_db=3, bass_db=4, level=0.2), 8)
           for k in range(2)]
    hpath, _ = make_profile(OUT, "Test too hot", hot, fs)
    mix44 = music_like(44100, 30, 2, tilt_db_per_oct=-4.0, side_ratio=0.2, level=0.06)
    sf.write(OUT / "mix_44k.wav", mix44, 44100, subtype="FLOAT")
    return {"profile": ppath, "prof": prof, "hot": hpath}


def render(fx, inp, ceiling=-1.0, tag="", extra=(), profile=None):
    out = OUT / f"out_{inp.stem}{tag}.wav"
    rep = OUT / f"report_{inp.stem}{tag}.json"
    r = subprocess.run([str(tool()), "--profile", str(profile or fx["profile"]), "--in", str(inp), "--out", str(out),
                        "--ceiling", str(ceiling), "--report", str(rep), *extra], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    return json.loads(rep.read_text()), out


@pytest.mark.parametrize("inp,ceiling", [("mix_48k.wav", -1.0), ("mix_48k.wav", -0.3), ("mix_48k.wav", -2.0), ("mix_44k.wav", -1.0)])
def test_master_meets_targets(fixtures, inp, ceiling):
    rep, out = render(fixtures, OUT / inp, ceiling, tag=f"_{ceiling}")
    key = f"{inp}@{ceiling}"
    REPORT[key] = {k: rep[k] for k in ("input_lufs", "target_lufs", "output_lufs", "output_true_peak_dbtp", "ab_bypass_lufs",
                                       "ab_level_matched_lufs", "spectral_error_before_db", "spectral_error_after_db", "width_error_before",
                                       "width_error_after", "refine_pass_lufs", "latency_samples", "match_gain_db")}
    # limiter ceiling within 0.1 dBTP (measured with the shared BS.1770 true-peak meter)
    assert rep["output_true_peak_dbtp"] <= ceiling + 0.1, rep["output_true_peak_dbtp"]
    # loudness matches the profile
    assert abs(rep["output_lufs"] - rep["target_lufs"]) <= 0.5
    # A/B: bypass is the untouched input; level-matched processed is within 0.5 LU of it
    assert abs(rep["ab_bypass_lufs"] - rep["input_lufs"]) < 0.01
    assert abs(rep["ab_bypass_true_peak_dbtp"] - rep["input_true_peak_dbtp"]) < 0.01
    assert abs(rep["ab_level_matched_lufs"] - rep["ab_bypass_lufs"]) <= 0.5
    # spectral error must drop substantially
    assert rep["spectral_error_after_db"] < 0.5 * rep["spectral_error_before_db"]
    assert rep["width_error_after"] < rep["width_error_before"]
    # independent check with the Python analyzer on the written file
    s = analyze_file(str(out))
    assert abs(s["loudness"]["integrated_lufs"] - rep["output_lufs"]) < 0.01
    assert s["peak"]["true_peak_dbtp"] <= ceiling + 0.1


def test_unreachable_target_still_safe(fixtures):
    """A profile louder than this mix can reach at the ceiling: the limiter still holds the ceiling, the report
    says the target was not reached, and level-matched A/B still works."""
    rep, _ = render(fixtures, OUT / "mix_48k.wav", -1.0, tag="_hot", profile=fixtures["hot"])
    REPORT["unreachable"] = {k: rep[k] for k in ("target_lufs", "output_lufs", "output_true_peak_dbtp", "target_reached",
                                                 "ab_level_matched_lufs", "ab_bypass_lufs")}
    assert rep["output_true_peak_dbtp"] <= -0.9
    if rep["target_reached"] is False:
        assert rep["output_lufs"] < rep["target_lufs"]
    assert abs(rep["ab_level_matched_lufs"] - rep["ab_bypass_lufs"]) <= 0.5


def test_latency_compensated_alignment(fixtures):
    """With EQ and width at 0 and a ceiling far above the signal, the output is the input times a gain,
    sample aligned (proves latency compensation and an identity FIR)."""
    rep, out = render(fixtures, OUT / "mix_48k.wav", 0.0, tag="_identity", extra=("--eq", "0", "--width", "0", "--dyn", "0", "--no-gain"))
    x, _ = sf.read(OUT / "mix_48k.wav", dtype="float64")
    y, _ = sf.read(out, dtype="float64")
    # pick the gain by least squares on the middle of the file, then check residual
    a, b = x[48000:-48000], y[48000:-48000]
    g = float(np.sum(a * b) / np.sum(a * a))
    resid = 10 * np.log10(np.mean((b - g * a) ** 2) / np.mean((g * a) ** 2))
    REPORT["identity_residual_db"] = round(resid, 1)
    assert rep["output_true_peak_dbtp"] < -0.05     # limiter idle: input peaks are near -9.6 dBTP
    assert abs(g - 1.0) < 1e-3 and resid < -90, (g, resid)


# ---------------------------------------------------------------- v1.1: dynamics match + colour
def sections(x, fs, quiet_db, period_s=8.0):
    """Alternating quiet/loud sections (smooth 0.5 s ramps) so short-term loudness has a wide spread."""
    t = np.arange(len(x)) / fs
    ph = (t % period_s) / period_s
    env = np.where(ph < 0.5, 10 ** (quiet_db / 20), 1.0)
    k = int(0.5 * fs)
    c = np.concatenate([[0.0], np.cumsum(np.pad(env, (k // 2, k - k // 2 - 1), mode="edge"))])
    env = (c[k:] - c[:-k]) / k                      # moving average (fast)
    return (x * env[:, None]).astype(np.float32)


@pytest.fixture(scope="module")
def dyn_fixtures(fixtures):
    fs = 48000
    mix = sections(music_like(fs, 48, 3, tilt_db_per_oct=-3.0, side_ratio=0.3, level=0.06), fs, -10.0)
    sf.write(OUT / "mix_dynamic_48k.wav", mix, fs, subtype="FLOAT")
    return {"mix": OUT / "mix_dynamic_48k.wav"}


def test_dynamics_match_moves_spread_toward_profile(fixtures, dyn_fixtures):
    """A mix with 10 dB quiet/loud sections against compact references: the dynamics stage compresses so the
    short-term loudness spread (p95 - p10) moves most of the way to the profile's; loudness and ceiling still hold."""
    on, _ = render(fixtures, dyn_fixtures["mix"], -1.0, tag="_dyn1", extra=("--dyn", "1"))
    off, _ = render(fixtures, dyn_fixtures["mix"], -1.0, tag="_dyn0", extra=("--dyn", "0"))
    REPORT["dynamics"] = {k: on[k] for k in ("input_spread_lu", "output_spread_lu", "profile_spread_lu", "dyn_ratio",
                                             "dyn_threshold_db", "dyn_loudness_delta_db", "output_lufs", "target_lufs",
                                             "output_true_peak_dbtp", "input_lra_lu", "profile_lra_lu")}
    REPORT["dynamics"]["output_spread_lu_dyn_off"] = off["output_spread_lu"]
    assert on["dyn_ratio"] > 1.2 and off["dyn_ratio"] == 1.0
    gap_in = on["input_spread_lu"] - on["profile_spread_lu"]
    assert gap_in > 3
    assert abs(on["output_spread_lu"] - on["profile_spread_lu"]) < 0.5 * gap_in
    assert on["output_spread_lu"] < off["output_spread_lu"] - 2
    assert abs(on["output_lufs"] - on["target_lufs"]) <= 0.5
    assert on["output_true_peak_dbtp"] <= -0.9
    # the histogram prediction should land the first pass near the target (refine fixes the rest)
    assert abs(on["refine_pass_lufs"][0] - on["target_lufs"]) < 2.0


def test_dynamics_off_when_already_compact(fixtures):
    """References louder/more compact than nothing: the existing quiet mix has a pulse but steady sections. If its
    spread is within 0.5 LU of the profile's (or smaller), no dynamics compression is applied."""
    rep, _ = render(fixtures, OUT / "mix_48k.wav", -1.0, tag="_dyncheck", extra=("--dyn", "1"))
    if rep["input_spread_lu"] <= rep["profile_spread_lu"] + 0.5:
        assert rep["dyn_ratio"] == 1.0
    else:
        assert rep["dyn_ratio"] > 1.0


def pump_depth_db(path):
    """Beat-to-beat level swing: 90th minus 10th percentile of 10 ms RMS frames (dB), middle of the file."""
    y, fs = sf.read(path, dtype="float64")
    y = y[2 * fs:-2 * fs].mean(axis=1)
    n = int(0.01 * fs)
    fr = y[: len(y) // n * n].reshape(-1, n)
    db = 10 * np.log10(np.mean(fr ** 2, axis=1) + 1e-20)
    return float(np.percentile(db, 90) - np.percentile(db, 10))


def test_glue_tames_the_pulse_with_makeup(fixtures):
    """The test mix has a kick-like pulse. Glue (2:1, 30 ms attack) reduces the beat-to-beat level swing; its
    predicted makeup keeps the first render near the target, and refine still lands on it under the ceiling.
    (Crest factor can't show this: target loudness and ceiling pin it.)"""
    plain, p_out = render(fixtures, OUT / "mix_48k.wav", -1.0, tag="_glue0", extra=("--dyn", "0", "--glue", "0"))
    glued, g_out = render(fixtures, OUT / "mix_48k.wav", -1.0, tag="_glue1", extra=("--dyn", "0", "--glue", "1"))
    d0, d1 = pump_depth_db(p_out), pump_depth_db(g_out)
    REPORT["glue"] = {"pulse_swing_off_db": round(d0, 2), "pulse_swing_on_db": round(d1, 2),
                      "makeup_db": glued["glue_makeup_db"], "first_pass_lufs": glued["refine_pass_lufs"][0],
                      "target": glued["target_lufs"]}
    assert glued["glue_makeup_db"] > 0
    assert d1 < d0 - 0.5
    assert abs(glued["output_lufs"] - glued["target_lufs"]) <= 0.5
    assert glued["output_true_peak_dbtp"] <= -0.9


def tone_file(name, fs, freqs, amp, seconds=4.0):
    t = np.arange(int(fs * seconds)) / fs
    x = sum(np.sin(2 * np.pi * f * t) for f in freqs) * amp
    path = OUT / name
    sf.write(path, np.stack([x, x], axis=1).astype(np.float32), fs, subtype="FLOAT")
    return path


def spectrum_db(path):
    y, fs = sf.read(path, dtype="float64")
    y = y[int(fs):int(fs) + 65536, 0]             # skip the start (smoothing), 2^16 points
    w = np.blackman(len(y))
    Y = np.abs(np.fft.rfft(y * w)) / np.sum(w) * 2
    return np.fft.rfftfreq(len(y), 1 / fs), 20 * np.log10(Y + 1e-15)


def band_level(f, Y, fc, bw=40.0):
    m = np.abs(f - fc) <= bw
    return 10 * np.log10(np.sum(10 ** (Y[m] / 10)) + 1e-30)


FLAT = ("--eq", "0", "--width", "0", "--dyn", "0", "--no-gain")


def test_saturation_adds_harmonics_with_little_aliasing(fixtures):
    fs = 48000
    tone = tone_file("tone_1k.wav", fs, [1000.0], 0.5)
    _, clean = render(fixtures, tone, 0.0, tag="_sat0", extra=(*FLAT, "--sat", "0"))
    _, sat = render(fixtures, tone, 0.0, tag="_sat1", extra=(*FLAT, "--sat", "0.6"))
    f, Yc = spectrum_db(clean)
    _, Ys = spectrum_db(sat)
    fund = band_level(f, Ys, 1000)
    h2, h3 = band_level(f, Ys, 2000) - fund, band_level(f, Ys, 3000) - fund
    clean_h = max(band_level(f, Yc, 2000), band_level(f, Yc, 3000)) - band_level(f, Yc, 1000)
    # energy away from every harmonic of 1 kHz (aliases of harmonics above Nyquist land between them at 48 kHz?
    # no: 48 kHz is a multiple of 1 kHz, so test the 7 kHz tone below for aliasing)
    REPORT["saturation"] = {"h2_db": round(h2, 1), "h3_db": round(h3, 1), "clean_harmonics_db": round(clean_h, 1)}
    assert clean_h < -100
    assert h2 > -50 and h3 > -40       # even (asymmetry) and odd harmonics present

    tone7 = tone_file("tone_7k.wav", fs, [7100.0], 0.5)
    _, sat7 = render(fixtures, tone7, 0.0, tag="_sat7", extra=(*FLAT, "--sat", "0.6"))
    f, Y7 = spectrum_db(sat7)
    fund7 = band_level(f, Y7, 7100)
    harm = [7100 * k for k in range(1, 4) if 7100 * k < fs / 2 - 100]
    mask = np.ones_like(f, dtype=bool)
    for h in harm:
        mask &= np.abs(f - h) > 60
    mask &= (f > 30) & (f < 20000)
    alias = 10 * np.log10(np.sum(10 ** (Y7[mask] / 10)) + 1e-30) - fund7
    REPORT["saturation"]["alias_db_7k"] = round(alias, 1)
    assert alias < -45


def test_exciter_adds_upper_harmonics_mainly_above_its_frequency(fixtures):
    fs = 48000
    hi = tone_file("tone_3k.wav", fs, [3000.0], 0.2)
    _, off = render(fixtures, hi, 0.0, tag="_ex0", extra=(*FLAT, "--excite", "0"))
    _, on = render(fixtures, hi, 0.0, tag="_ex1", extra=(*FLAT, "--excite", "1", "--excite-freq", "2000"))
    f, Y0 = spectrum_db(off)
    _, Y1 = spectrum_db(on)
    rel6k = band_level(f, Y1, 6000) - band_level(f, Y1, 3000)
    rise6k = band_level(f, Y1, 6000) - band_level(f, Y0, 6000)
    lo = tone_file("tone_500.wav", fs, [500.0], 0.2)
    _, lo_on = render(fixtures, lo, 0.0, tag="_ex500", extra=(*FLAT, "--excite", "1", "--excite-freq", "2000"))
    _, Yl = spectrum_db(lo_on)
    lo_h = max(band_level(f, Yl, 1000), band_level(f, Yl, 2000)) - band_level(f, Yl, 500)
    REPORT["exciter"] = {"h2_of_3k_rel_db": round(rel6k, 1), "rise_at_6k_db": round(rise6k, 1),
                         "harmonics_of_500hz_rel_db": round(lo_h, 1)}
    assert rel6k > -20 and rise6k > 40      # a strong new 6 kHz harmonic of the 3 kHz tone
    assert lo_h < -35                       # a 500 Hz tone (well below 2 kHz) gets almost nothing


def test_zz_write_report():
    (ROOT / "build").mkdir(exist_ok=True)
    (ROOT / "build" / "step3_report.json").write_text(json.dumps(REPORT, indent=1))
