"""Step 6 checker: TK Flag MIDI flags (exports from the hidden-REAPER run), GLUE MIDI analysis on the same files,
clash sidecar, key handling, live rescan, jump, and MIDI pass-through. Usage: step6_check.py <build/step6>.
Writes <build/step6>/step6_report.json. Exit 0 = all checks pass."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema
import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
from tk_glue import midi_analysis as ma  # noqa: E402

SPQ = 0.6  # seconds per quarter note at 100 BPM


def kv(p: Path) -> dict:
    d = {}
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                d[k] = v
    return d


def score(planted: list[dict], flags: list[dict], typ: str) -> dict:
    """Exact matching: same type, onset within 1 ms of the planted note, value within 0.5 ms (timing)."""
    hit, fp = set(), 0
    for f in flags:
        if f["type"] != typ:
            continue
        m = None
        for i, p in enumerate(planted):
            if i in hit:
                continue
            t_p = p["qn"] * SPQ + (p.get("ms", 0) / 1000.0 if typ == "timing" else 0)
            if abs(f["t0"] - t_p) < 0.001 and (typ != "timing" or abs(f["value"] - p["ms"]) < 0.5):
                m = i
                break
        if m is None:
            fp += 1
        else:
            hit.add(m)
    tp, fn = len(hit), len(planted) - len(hit)
    return {"tp": tp, "fp": fp, "fn": fn, "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None}


def from_export(doc: dict) -> list[dict]:
    return [{"type": f["type"], "t0": f["time_start_s"], "value": f["deviation"]["value"], "conf": f["confidence"],
             "fix": f["suggested_fix"], "item": f.get("item_guid"), "source": f.get("source")} for f in doc["flags"]]


def main() -> int:
    s6 = Path(sys.argv[1])
    fix, run = s6 / "fixtures", s6 / "run"
    truth = json.loads((fix / "truth.json").read_text())
    res = kv(run / "midi_result.txt")
    schema = json.loads((ROOT / "shared" / "spec" / "analysis.v1.schema.json").read_text())
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), str(detail)))

    check("REAPER run finished", res.get("done") == "1", res.get("error", ""))
    report = {"plugin": {}, "glue": {}}
    # ---- plugin exports
    for tr in ("Lead", "Bass", "Keys"):
        p = run / "exports" / f"{tr}.flags.json"
        if not p.exists():
            check(f"{tr}: export exists", False)
            continue
        doc = json.loads(p.read_text())
        try:
            jsonschema.validate(doc, schema); valid = True
        except jsonschema.ValidationError as e:
            valid = False; print(e.message[:200])
        check(f"{tr}: export validates against tk.analysis v1", valid)
        fl = from_export(doc)
        pl = [x for x in truth["planted"] if x["track"] == tr]
        st = score([x for x in pl if x["type"] == "timing"], fl, "timing")
        so = score([x for x in pl if x["type"] == "out_of_key"], fl, "out_of_key")
        report["plugin"][tr] = {"timing": st, "out_of_key": so}
        check(f"{tr}: off-grid notes exact (precision and recall 100%)", st["fp"] == 0 and st["fn"] == 0,
              f"tp {st['tp']} fp {st['fp']} fn {st['fn']}")
        check(f"{tr}: out-of-key notes (precision and recall 100%)", so["fp"] == 0 and so["fn"] == 0,
              f"tp {so['tp']} fp {so['fp']} fn {so['fn']}")
        midi_rows = [f for f in fl if f["source"] == "midi"]
        check(f"{tr}: every MIDI flag carries item GUID + note index + fix", all(f["item"] and "midi_note_index" in f["fix"] for f in midi_rows),
              f"{len(midi_rows)} rows")
        check(f"{tr}: detected key E minor", res.get(f"key_{tr}") == "E minor", f"{res.get(f'key_{tr}')} ({res.get(f'keyconf_{tr}')})")
    # timing values exact: compare to planted ms
    lead = json.loads((run / "exports" / "Lead.flags.json").read_text()) if (run / "exports" / "Lead.flags.json").exists() else {"flags": []}
    errs = []
    for f in from_export(lead):
        if f["type"] == "timing":
            p = min((x for x in truth["planted"] if x["type"] == "timing" and x["track"] == "Lead"),
                    key=lambda x: abs(x["qn"] * SPQ + x["ms"] / 1000 - f["t0"]))
            errs.append(abs(f["value"] - p["ms"]))
    report["plugin"]["lead_timing_value_max_err_ms"] = max(errs) if errs else None

    # ---- GLUE on the same .mid files
    tracks = {n: ma.read_mid(fix / f) for n, f in truth["tracks"].items()}
    for n, v in tracks.items():
        for x in v:
            x.track = n
    key = ma.detect_key([x for v in tracks.values() for x in v])
    check("GLUE: key E minor", key.name == "E minor", f"{key.name} ({key.confidence:.2f})")
    for tr, notes in tracks.items():
        fl = [{"type": f.type, "t0": f.note.qn_start * SPQ, "value": f.value} for f in ma.note_flags(notes, key, 100.0)]
        pl = [x for x in truth["planted"] if x["track"] == tr]
        st = score([x for x in pl if x["type"] == "timing"], fl, "timing")
        so = score([x for x in pl if x["type"] == "out_of_key"], fl, "out_of_key")
        report["glue"][tr] = {"timing": st, "out_of_key": so}
        check(f"GLUE {tr}: off-grid + out-of-key exact", st["fp"] == so["fp"] == st["fn"] == so["fn"] == 0,
              f"timing {st['tp']}/{st['fp']}/{st['fn']} ook {so['tp']}/{so['fp']}/{so['fn']}")
    cl = ma.clashes(tracks, 100.0)
    planted_c = [x for x in truth["planted"] if x["type"] == "clash"]
    lead_c = [f for f in cl if f.note.track == "Lead"]
    hit = sum(1 for p in planted_c if any(abs(f.note.qn_start - p["qn"]) < 1e-6 and f.note.pitch == p["pitch"] for f in lead_c))
    keys_expected = sum(len(p["partners"]) for p in planted_c)
    keys_c = [f for f in cl if f.note.track == "Keys"]
    report["glue"]["clash"] = {"planted": len(planted_c), "lead_hits": hit, "lead_flags": len(lead_c),
                               "keys_flags": len(keys_c), "keys_expected": keys_expected, "other": len(cl) - len(lead_c) - len(keys_c)}
    check("GLUE: clashes found exactly (lead side)", hit == len(planted_c) == len(lead_c), report["glue"]["clash"])
    check("GLUE: clashes on the keys side", len(keys_c) == keys_expected and len(cl) == len(lead_c) + len(keys_c), report["glue"]["clash"])

    # ---- sidecar -> FLAG
    check("GLUE CLI ran from REAPER (ExecProcess)", "flags, key E minor" in res.get("glue_exec", ""), res.get("glue_exec", "")[:120])
    check("FLAG shows the sidecar clashes on Lead and Keys (and none on Bass)",
          res.get("clash_loaded") == "1" and res.get("n_glue_clash_Lead") == str(len(lead_c))
          and res.get("n_glue_clash_Keys") == str(len(keys_c)) and res.get("n_glue_clash_Bass") == "0",
          f"Lead {res.get('n_glue_clash_Lead')} Keys {res.get('n_glue_clash_Keys')} Bass {res.get('n_glue_clash_Bass')}")
    # ---- key settings
    check("user-set key C major is used", res.get("lead_key_set") == "C major", res.get("lead_key_set"))
    check("C major flags more lead notes than E minor (F#/D# etc.)",
          int(res.get("n_ook_lead_cmajor", 0)) > int(res.get("n_ook_lead_auto", 0)) > 0,
          f"C major {res.get('n_ook_lead_cmajor')} vs auto {res.get('n_ook_lead_auto')}")
    check("Key Off disables out-of-key flags", res.get("n_ook_lead_off") == "0", res.get("n_ook_lead_off"))
    # ---- rescan after an edit
    b, a, u = (int(res.get(k, -1)) for k in ("rescan_before", "rescan_after_edit", "rescan_after_undo"))
    check("editing a note re-scans (one more off-grid flag), undo restores", a == b + 1 and u == b, f"{b} -> {a} -> {u}")
    # ---- jump
    first = min((f["t0"] for f in from_export(lead)), default=-1)
    check("jump to flag #1 moves the edit cursor", abs(float(res.get("jump_cursor", -9)) - first) < 1e-3,
          f"{res.get('jump_cursor')} vs {first:.6f}")
    # ---- MIDI pass-through
    rw = sorted((run / "renders").glob("*with_flag*.wav"))
    ro = sorted((run / "renders").glob("*without_flag*.wav"))
    if rw and ro:
        x, _ = sf.read(rw[-1]); y, _ = sf.read(ro[-1])
        n = min(len(x), len(y))
        rms = float(np.sqrt(np.mean(x[:n] ** 2)))
        diff = float(np.sqrt(np.mean((x[:n] - y[:n]) ** 2)))
        rel = 20 * np.log10(diff / rms) if diff > 0 else -999
        report["passthrough"] = {"rms_dbfs": 20 * np.log10(rms + 1e-12), "diff_rel_db": rel}
        check("MIDI passes through FLAG to ReaSynth (render identical with and without FLAG)", rms > 1e-3 and rel < -90,
              f"level {20 * np.log10(rms + 1e-12):.1f} dBFS, difference {rel:.1f} dB")
    else:
        check("MIDI pass-through renders exist", False)

    report["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    report["reaper_result"] = res
    (s6 / "step6_report.json").write_text(json.dumps(report, indent=1, default=str))
    for n, ok, d in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {n}" + (f"  ({d})" if d else ""))
    npass = sum(ok for _, ok, _ in checks)
    print(f"\n{npass}/{len(checks)} checks pass")
    return 0 if npass == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
