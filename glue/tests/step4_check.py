"""Step 4 checker: reads build/step4/run/phase_*.txt + contrib_result.txt written by the hidden-REAPER
test (jsfx/test/contrib_test.lua) and checks attribution, calibration and the 41-instance behaviour.
Writes build/step4/step4_report.json. Exit 0 = pass."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

NB = 31
FS = 48000
N = 16384
HOP = N // 2


def parse_phase(path: Path):
    slots, summary = [], None
    for line in path.read_text().splitlines():
        if line.startswith("slot="):
            head, bands = line.split(" bands=")
            kv = dict(p.split("=", 1) for p in head.split(" ") if "=" in p)
            slots.append({
                "slot": int(kv["slot"]), "own": int(kv["own"]), "beat": int(kv["beat"]),
                "track": int(kv["track"]), "chain": int(kv["chain"]), "secs": float(kv["secs"]),
                "total": float(kv["total"]), "name": kv.get("name", ""),
                "bands": np.array([float(x) for x in bands.split(",")]),
            })
        elif line.startswith("summary"):
            head, bands = line.split(" bands=")
            kv = dict(p.split("=", 1) for p in head.split(" ")[1:])
            bb = [x.split(":") for x in bands.split(",")]
            summary = {k: int(v) for k, v in kv.items()}
            summary["total"] = np.array([float(x[0]) for x in bb])
            summary["top"] = [int(x[1]) for x in bb]
            summary["share"] = np.array([float(x[2]) for x in bb])
    return slots, summary


def ref_bands(wav: Path, sec: float) -> np.ndarray:
    """Same estimator as the JSFX (Hann N=16384, hop N/2, fractional bin overlap), whole-signal mean."""
    x, fs = sf.read(wav, dtype="float64")
    assert fs == FS
    x = x[: int(sec * FS)]
    w = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N) / N)
    w2 = np.sum(w**2)
    df = FS / N
    k = np.arange(N // 2 + 1)
    acc = np.zeros(NB)
    frames = 0
    padded = np.vstack([np.zeros((N - HOP, 2)), x])          # JSFX ring starts at zeros
    for start in range(0, len(padded) - N + 1, HOP):
        seg = padded[start:start + N] * w[:, None]
        X = np.fft.rfft(seg, axis=0)
        p = (np.abs(X[:, 0]) ** 2 + np.abs(X[:, 1]) ** 2) / (N * w2)   # one-sided, mean of L/R
        for b in range(NB):
            fc = 1000 * 2 ** ((b - 17) / 3)
            lo, hi = fc * 2 ** (-1 / 6) / df, min(fc * 2 ** (1 / 6) / df, N / 2 - 0.5)
            kk = k[1:N // 2]
            ov = np.clip(np.minimum(hi, kk + 0.5) - np.maximum(lo, kk - 0.5), 0, None)
            acc[b] += np.sum(ov * p[1:N // 2])
        frames += 1
    return acc / frames


def db(x):
    return 10 * np.log10(np.maximum(x, 1e-30))


def main(s4: Path) -> int:
    run = s4 / "run"
    res = dict(l.split("=", 1) for l in (run / "contrib_result.txt").read_text().splitlines() if "=" in l)
    checks, info = [], {}

    def check(name, ok, detail):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    check("run completed", res.get("done") == "1" and "error" not in res, res.get("error", "ok"))
    if "error" in res or not (run / "phase_A.txt").exists():
        print(json.dumps(checks, indent=1)); return 1

    # ---- Phase A: sine on track A, noise on track B ----
    slots, summ = parse_phase(run / "phase_A.txt")
    A = [s for s in slots if s["track"] == 0]
    B = [s for s in slots if s["track"] == 1]
    check("A: one slot per send", len(A) == 1 and len(B) == 1 and len(slots) == 2, f"{len(slots)} slots")
    A, B = A[0], B[0]
    tot = A["bands"] + B["bands"]
    shareA = A["bands"] / tot
    shareB = B["bands"] / tot
    k1 = 17
    far = [b for b in range(NB) if abs(b - k1) >= 3]
    # expected share from the actual files (white noise does put ~0.3% of the band's power in there)
    refS = ref_bands(s4 / "fixtures" / "sine_1k.wav", 10.0)
    refN = ref_bands(s4 / "fixtures" / "noise.wav", 10.0)
    expA = refS[k1] / (refS[k1] + refN[k1])
    check("A: 1 kHz band attributed to the sine track (>= 99%, within 0.1 pt of the expected share)",
          shareA[k1] >= 0.99 and abs(shareA[k1] - expA) <= 0.001,
          f"sine share {shareA[k1]*100:.3f}% (expected {expA*100:.3f}% from the files)")
    check("A: bands >= 1 octave from 1 kHz attributed to the noise track", shareB[far].min() >= 0.99,
          f"noise share min {shareB[far].min()*100:.3f}% (band {far[int(np.argmin(shareB[far]))]})")
    check("A: view agrees (top contributor per band)",
          summ["top"][k1] == A["slot"] and all(summ["top"][b] == B["slot"] for b in far)
          and abs(summ["share"][k1] - shareA[k1]) < 1e-4,
          f"view top in 1 kHz band = slot {summ['top'][k1]} (sine slot {A['slot']}), share {summ['share'][k1]:.5f}")
    sine_ms = 0.25**2 / 2
    err_sine = float(db(A["total"]) - db(sine_ms))
    check("A: sine level calibration within 0.2 dB", abs(err_sine) <= 0.2, f"{err_sine:+.3f} dB")
    ref = ref_bands(s4 / "fixtures" / "noise.wav", 10.0)
    dev = db(B["bands"]) - db(ref)
    hi_bands = [b for b in range(NB) if 1000 * 2 ** ((b - 17) / 3) >= 100]
    check("A: noise bands match a Python reference (>=100 Hz within 0.25 dB, all within 1 dB)",
          np.abs(dev[hi_bands]).max() <= 0.25 and np.abs(dev).max() <= 1.0,
          f"max |dev| {np.abs(dev[hi_bands]).max():.3f} dB (>=100 Hz), {np.abs(dev).max():.3f} dB (all)")
    # second render after Reset (same instances) must give the same result
    sA2, _ = parse_phase(run / "phase_A2.txt")
    B2n = [s for s in sA2 if s["track"] == 1][0]
    d2 = float(np.abs(db(B2n["bands"]) - db(B["bands"]))[hi_bands].max())
    # A render can include one extra hop of post-roll silence (59 vs 60 frames = 0.07 dB over 10 s);
    # silent frames are counted on purpose so tracks that drop out keep honest shares.
    check("A: second render after Reset reproduces the first (within 0.15 dB)", d2 <= 0.15,
          f"max diff {d2:.3f} dB (frames {round(B['secs']*48000/8192)} vs {round(B2n['secs']*48000/8192)})")
    info["A_sine_share_1k"] = float(shareA[k1])
    info["A_noise_dev_db"] = [round(float(d), 3) for d in dev]
    info["A_render_sec"] = float(res["phaseA_render_sec"])
    check("A: names script published track names", res.get("names_table_track0") == "Sine A"
          and res.get("names_table_track1") == "Noise B",
          f"{res.get('names_table_track0')!r}, {res.get('names_table_track1')!r}")

    # ---- Phase B1: 41 sends, realtime play ----
    s1, sum1 = parse_phase(run / "phase_B1.txt")
    live1 = [s for s in s1 if s["beat"] > 0]
    keys = sorted((s["track"], s["chain"]) for s in live1)
    want = sorted([(t, 0) for t in range(40)] + [(0, 1)])
    check("B1: all 41 sends hold their own slot (stale phase-A slots freed)",
          keys == want and len(s1) == 41 and len({s["slot"] for s in s1}) == 41,
          f"{len(s1)} owned slots, {len(live1)} publishing")
    check("B1: realtime playback ran and the view drew its window",
          float(res.get("B1_play_pos", 0)) > 4 and sum1["gfx"] > 0 and sum1["nact"] == 41,
          f"play pos {res.get('B1_play_pos')} s, gfx frames {sum1['gfx']}, view sees {sum1['nact']}")

    # ---- Phase B2: long-term render with 41 sends ----
    s2, sum2 = parse_phase(run / "phase_B2.txt")
    by = {(s["track"], s["chain"]): s for s in s2}
    beats_ok = all(by[k]["beat"] > next(x for x in s1 if (x["track"], x["chain"]) == k)["beat"] for k in want)
    tot2 = sum(s["bands"] for s in s2)
    shares, tops_ok, worst = [], True, (1.0, -1)
    for b in range(NB):
        own = by[(b, 0)]["bands"][b] + (by[(0, 1)]["bands"][b] if b == 0 else 0)
        sh = own / tot2[b]
        shares.append(float(sh))
        top = sum2["top"][b]
        ok_top = top == by[(b, 0)]["slot"] or (b == 0 and top == by[(0, 1)]["slot"])
        tops_ok &= ok_top
        if b >= 3 and sh < worst[0]:
            worst = (sh, b)
    check("B2: every band's own sine track is the top contributor (view)", tops_ok and beats_ok,
          f"all 41 advanced: {beats_ok}")
    check("B2: band share >= 90% for bands >= 31 Hz", worst[0] >= 0.9,
          f"lowest {worst[0]*100:.2f}% (band {worst[1]})")
    info["B2_band_shares"] = [round(x, 4) for x in shares]
    rt = float(res["B2_render_sec"]); speed = 20.0 / rt
    info["B2_render_speed_x_realtime"] = round(speed, 2)
    check("B2: 41 instances render faster than realtime", speed > 1.0, f"{speed:.1f}x realtime ({rt:.2f} s for 20 s)")

    # ---- Phase B3: 5 sends deleted while playing ----
    s3, sum3 = parse_phase(run / "phase_B3.txt")
    tracks3 = sorted((s["track"], s["chain"]) for s in s3)
    want3 = [k for k in want if not (35 <= k[0] <= 39)]
    check("B3: deleted sends' slots freed, the other 36 kept", tracks3 == sorted(want3) and sum3["nact"] == 36,
          f"{len(s3)} owned slots, view sees {sum3['nact']}")

    report = {"checks": checks, "info": info}
    (s4 / "step4_report.json").write_text(json.dumps(report, indent=1))
    for c in checks:
        print(("PASS " if c["pass"] else "FAIL ") + c["check"] + " -- " + c["detail"])
    print("info:", json.dumps({k: v for k, v in info.items() if not isinstance(v, list)}))
    return 0 if all(c["pass"] for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
