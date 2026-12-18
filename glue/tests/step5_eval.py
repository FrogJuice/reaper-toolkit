"""Step 5 (FLAG audio) scoring: precision/recall of pitch and timing flags against planted truth.

Usage:
  step5_eval.py cli <fixtures_dir> <tk_flag_cli.exe> <out_dir>     run the offline CLI (same core) on every fixture
  step5_eval.py plugin <fixtures_dir> <export_dir> <out_dir>        score flags exported by the VST3 in REAPER

Matching rules (documented in docs/step5-report.md):
  pitch flag  -> the truth note whose [start, start+dur] contains the flag's midpoint; TP if that note was
                 planted AND the sign agrees. Each planted note counts once.
  timing flag -> the truth event whose actual onset is within 30 ms of the flag's onset; TP if planted and
                 the sign agrees.
  Any other flag is a false positive. Planted events without a TP flag are false negatives.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

PITCH_CENTS, TIMING_MS, MIN_CONF = 20.0, 15.0, 0.5


def norm_flags(doc: dict) -> list[dict]:
    """Flags from either tk_flag_cli JSON or a tk.analysis v1 export -> [{type,t0,t1,value,confidence,poly}]."""
    out = []
    if doc.get("format") == "tk.analysis":
        for f in doc["flags"]:
            out.append({"type": f["type"], "t0": f["time_start_s"], "t1": f["time_end_s"],
                        "value": f["deviation"]["value"], "confidence": f["confidence"],
                        "poly": f.get("source") == "audio_poly"})
    else:
        out = [dict(f) for f in doc["flags"]]
    return out


def flag_onset(f: dict) -> float:
    return f["t1"] if f["value"] > 0 else f["t0"]


def score(truth: dict, flags: list[dict]) -> dict:
    ev = truth["events"]
    r = {"pitch": {"tp": 0, "fp": 0, "fn": 0}, "timing": {"tp": 0, "fp": 0, "fn": 0}, "fp_detail": []}
    hit_p, hit_t = set(), set()
    for f in flags:
        if f["type"] == "pitch":
            mid = 0.5 * (f["t0"] + f["t1"])
            e = next((e for e in ev if e["t_actual"] <= mid <= e["t_actual"] + e["dur"]), None)
            if e and truth["pitched"] and e["pitch_planted"] and np.sign(e["cents"]) == np.sign(f["value"]) and e["i"] not in hit_p:
                hit_p.add(e["i"]); r["pitch"]["tp"] += 1
            else:
                r["pitch"]["fp"] += 1
                r["fp_detail"].append({"type": "pitch", "t": round(mid, 3), "value": round(f["value"], 1),
                                       "truth_cents": None if e is None else e.get("cents")})
        elif f["type"] == "timing":
            t = flag_onset(f)
            e = min(ev, key=lambda e: abs(e["t_actual"] - t))
            if abs(e["t_actual"] - t) < 0.03 and e["timing_planted"] and np.sign(e["timing_ms"]) == np.sign(f["value"]) and e["i"] not in hit_t:
                hit_t.add(e["i"]); r["timing"]["tp"] += 1
            else:
                r["timing"]["fp"] += 1
                r["fp_detail"].append({"type": "timing", "t": round(t, 3), "value": round(f["value"], 1),
                                       "truth_ms": e["timing_ms"] if abs(e["t_actual"] - t) < 0.03 else None})
    if truth["pitched"]:
        r["pitch"]["fn"] = sum(1 for e in ev if e["pitch_planted"]) - len(hit_p)
    r["timing"]["fn"] = sum(1 for e in ev if e["timing_planted"]) - len(hit_t)
    r["planted"] = {"pitch": sum(1 for e in ev if e.get("pitch_planted")) if truth["pitched"] else 0,
                    "timing": sum(1 for e in ev if e["timing_planted"])}
    return r


def accuracy(truth: dict, cli: dict) -> dict:
    """Measurement error of every event (planted or not), from the CLI's raw notes/onsets."""
    ev = truth["events"]
    on = cli["onsets"]
    terr, found = [], 0
    for e in ev:
        if not on:
            break
        o = min(on, key=lambda o: abs(o["t"] - e["t_actual"]))
        if abs(o["t"] - e["t_actual"]) < 0.03:
            found += 1
            terr.append(o["dev_ms"] - e["timing_ms"])
    out = {"onsets_detected": found, "events": len(ev), "extra_onsets": max(0, len(on) - found),
           "timing_err_ms_median_abs": float(np.median(np.abs(terr))) if terr else None,
           "timing_err_ms_p95_abs": float(np.percentile(np.abs(terr), 95)) if terr else None,
           "timing_bias_ms": float(np.median(terr)) if terr else None}
    notes = cli["notes"]
    if truth["pitched"]:
        cerr, nfound = [], 0
        for e in ev:
            cand = [n for n in notes if e["t_actual"] - 0.03 <= 0.5 * (n["t0"] + n["t1"]) <= e["t_actual"] + e["dur"]]
            if not cand:
                continue
            n = max(cand, key=lambda n: n["t1"] - n["t0"])
            if n["nearest"] != e["midi"]:
                continue
            nfound += 1
            cerr.append(n["cents"] - e["cents"])
        out.update({"notes_detected": nfound, "notes_total": len(notes),
                    "pitch_err_cents_median_abs": float(np.median(np.abs(cerr))) if cerr else None,
                    "pitch_err_cents_p95_abs": float(np.percentile(np.abs(cerr), 95)) if cerr else None})
    else:
        out["notes_total"] = len(notes)
        out["notes_poly_fraction"] = (sum(1 for n in notes if n["poly"]) / len(notes)) if notes else None
        out["notes_conf_ge_min"] = sum(1 for n in notes if n["confidence"] >= MIN_CONF)
    if truth.get("poly"):
        # timing flags that exist but are hidden at the default min confidence
        planted = [e for e in ev if e["timing_planted"]]
        low = 0
        for e in planted:
            o = min(on, key=lambda o: abs(o["t"] - e["t_actual"])) if on else None
            if o and abs(o["t"] - e["t_actual"]) < 0.03 and abs(o["dev_ms"]) > TIMING_MS and o["confidence"] < MIN_CONF:
                low += 1
        out["poly_timing_planted"] = len(planted)
        out["poly_timing_found_low_conf"] = low
    return out


def pr(d: dict) -> tuple[float | None, float | None]:
    tp, fp, fn = d["tp"], d["fp"], d["fn"]
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    return p, r


def summarize(results: dict) -> dict:
    by_case: dict[str, dict] = {}
    for name, res in results.items():
        case = name.rsplit("_s", 1)[0]
        c = by_case.setdefault(case, {"pitch": {"tp": 0, "fp": 0, "fn": 0}, "timing": {"tp": 0, "fp": 0, "fn": 0}, "files": 0})
        c["files"] += 1
        for k in ("pitch", "timing"):
            for m in ("tp", "fp", "fn"):
                c[k][m] += res["score"][k][m]
    tot = {"pitch": {"tp": 0, "fp": 0, "fn": 0}, "timing": {"tp": 0, "fp": 0, "fn": 0}}
    for case, c in by_case.items():
        for k in ("pitch", "timing"):
            c[k]["precision"], c[k]["recall"] = pr(c[k])
            for m in ("tp", "fp", "fn"):
                tot[k][m] += c[k][m]
    for k in ("pitch", "timing"):
        tot[k]["precision"], tot[k]["recall"] = pr(tot[k])
    return {"by_case": by_case, "total": tot}


def fmt(x):
    return "  -  " if x is None else f"{100 * x:5.1f}%"


def print_summary(s: dict) -> None:
    print(f"{'case':8} {'pitch P':>8} {'pitch R':>8} {'(tp/fp/fn)':>12}   {'timing P':>8} {'timing R':>8} {'(tp/fp/fn)':>12}")
    for case, c in list(s["by_case"].items()) + [("TOTAL", s["total"])]:
        p, t = c["pitch"], c["timing"]
        print(f"{case:8} {fmt(p['precision']):>8} {fmt(p['recall']):>8} {p['tp']:>4}/{p['fp']}/{p['fn']:<4}   "
              f"{fmt(t['precision']):>8} {fmt(t['recall']):>8} {t['tp']:>4}/{t['fp']}/{t['fn']:<4}")


def main() -> int:
    mode, fix, src, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
    out.mkdir(parents=True, exist_ok=True)
    results = {}
    for tpath in sorted(fix.glob("*.truth.json")):
        truth = json.loads(tpath.read_text())
        name = truth["name"]
        if mode == "cli":
            res_path = out / f"{name}.cli.json"
            subprocess.run([str(src), str(fix / f"{name}.wav"), "--bpm", str(truth["bpm"]), "--grid", "4",
                            "--pitch", str(PITCH_CENTS), "--timing", str(TIMING_MS), "--minconf", str(MIN_CONF),
                            "--out", str(res_path)], check=True)
            doc = json.loads(res_path.read_text())
            entry = {"score": score(truth, norm_flags(doc)), "accuracy": accuracy(truth, doc)}
        else:
            exp = src / f"{name}.flags.json"
            if not exp.exists():
                entry = {"score": {"pitch": {"tp": 0, "fp": 0, "fn": 0}, "timing": {"tp": 0, "fp": 0, "fn": 0}},
                         "missing": True}
            else:
                doc = json.loads(exp.read_text())
                entry = {"score": score(truth, norm_flags(doc))}
        results[name] = entry
    s = summarize(results)
    (out / f"step5_{mode}_scores.json").write_text(json.dumps({"summary": s, "files": results}, indent=1))
    print_summary(s)
    if mode == "cli":
        print("\naccuracy (all events, raw measurements):")
        for name, e in results.items():
            a = e["accuracy"]
            print(f"  {name:10} " + " ".join(f"{k}={round(v, 2) if isinstance(v, float) else v}" for k, v in a.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
