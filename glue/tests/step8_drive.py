"""Step 8 driver: GLUE auto-fix on the Step 7 test project in a running hidden REAPER (bridge).
Usage: step8_drive.py <build/step8>. Exit 0 = all checks pass. Writes <build/step8>/step8_report.json."""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
from tk_glue import fix as fx  # noqa: E402
from tk_glue.bridge import Bridge  # noqa: E402
from tk_glue.project import analyze  # noqa: E402


def norm_rpp(b: bytes) -> bytes:
    """The first line of a saved .rpp carries the save timestamp (<REAPER_PROJECT 0.1 "ver" TIMESTAMP ...>)."""
    lines = b.split(b"\n")
    lines[0] = re.sub(rb'^(<REAPER_PROJECT \S+ "[^"]*" )\d+', rb"\1<t>", lines[0])
    return b"\n".join(lines)


def residuals(doc: dict, ops: list[dict], note_t: dict) -> dict:
    """For each op, the deviation measured now at the same place (threshold-0 analysis), or 0 if nothing found."""
    out = {}
    flags = doc["flags"]
    for op in ops:
        tr = op["track"]
        if op["kind"] == "stretch_marker":
            target = op["onset_s"] + (op["shift_s"] if op["accept"] else 0.0)   # a rejected onset stays where it was
            cands = [f for f in flags if f.get("track_name") == tr and f["type"] == "timing" and f.get("source", "").startswith("audio")
                     and abs(f["detail"]["onset_s"] - target) < 0.03]
            out[op["id"]] = min((f["deviation"]["value"] for f in cands), key=abs, default=0.0)
        elif op["kind"] in ("pitch_envelope", "take_pitch"):
            mid = 0.5 * (op["t0"] + op["t1"])
            cands = [f for f in flags if f.get("track_name") == tr and f["type"] == "pitch" and f["time_start_s"] - 0.02 <= mid <= f["time_end_s"] + 0.02]
            out[op["id"]] = min((f["deviation"]["value"] for f in cands), key=abs, default=0.0)
        elif op["kind"] == "midi_note_move":
            cands = [f for f in flags if f.get("track_name") == tr and f["type"] == "timing" and f.get("source") == "midi"
                     and abs(f["time_start_s"] - note_t[op["id"]]) < 0.06]
            out[op["id"]] = min((f["deviation"]["value"] for f in cands), key=abs, default=0.0)
        elif op["kind"] == "midi_note_pitch":
            cands = [f for f in flags if f.get("track_name") == tr and f["type"] == "out_of_key" and abs(f["time_start_s"] - note_t[op["id"]]) < 0.001]
            out[op["id"]] = cands[0]["deviation"]["value"] if cands else 0.0
    return out


def main() -> int:
    b = Bridge(timeout=900)
    try:
        return run(b)
    finally:
        try:
            b.call("quit", timeout=10)
        except Exception:
            pass


def run(b) -> int:
    s8 = Path(sys.argv[1])
    checks, report = [], {}

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), str(detail)))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)

    b.wait_ready(120)
    info = b.call("project_info")
    rpp = Path(info["path"])
    rep = analyze(b, markers=False, mix=False, log=lambda s: None)
    side_p = Path(rep["sidecar"])
    sidecar = json.loads(side_p.read_text())

    # ---- plan at full strength; reject one audio timing flag and one MIDI flag
    plan = fx.make_plan(b, sidecar, 1.0)
    aud_t = [o for o in plan["ops"] if o["kind"] == "stretch_marker"]
    mid = [o for o in plan["ops"] if o["kind"].startswith("midi")]
    rejected = {aud_t[0]["id"], mid[0]["id"]}
    for o in plan["ops"]:
        o["accept"] = o["id"] not in rejected
    kinds = sorted({o["kind"] for o in plan["ops"]})
    report["plan"] = {"ops": len(plan["ops"]), "kinds": kinds, "manual": plan["manual"], "rejected": sorted(rejected)}
    check("plan covers every fix kind (stretch marker, pitch, MIDI move, MIDI transpose)",
          {"stretch_marker", "midi_note_move", "midi_note_pitch"} <= set(kinds) and ({"pitch_envelope", "take_pitch"} & set(kinds)), kinds)
    check("polyphonic pitch and clashes are left for manual handling",
          any("polyphonic" in m["reason"] for m in plan["manual"]) and any(m["type"] == "clash" for m in plan["manual"]),
          f"{len(plan['manual'])} manual")

    # ---- apply refuses without a dry run
    try:
        fx.apply(b, plan); refused = False
    except RuntimeError:
        refused = True
    check("apply refuses before a dry run", refused)

    b.call("save_project")
    a_rpp = s8 / "A_before.rpp"
    shutil.copyfile(rpp, a_rpp)
    # Control: a plain native REAPER edit + undo. REAPER's own undo restore rewrites some default-valued track lines
    # (LANEREC); GLUE's fix + undo must leave exactly what REAPER's own edit + undo leaves.
    b.call("control_edit"); b.call("undo"); b.call("save_project")
    ctl_rpp = s8 / "Ctl_native_edit_undo.rpp"
    shutil.copyfile(rpp, ctl_rpp)
    report["native_edit_undo_vs_before"] = _diff_lines(a_rpp, ctl_rpp)
    chunks0 = b.call("item_chunks")
    undo0 = b.call("can_undo")["undo"]

    # ---- dry run
    dr = fx.dry_run(b, plan)
    report["dry_run"] = dr
    check("dry run lists every op and validates them all", plan["dry_run_ok"] and all(r["status"] in ("would_apply", "rejected") for r in dr["ops"]),
          {r["status"] for r in dr["ops"]})
    check("dry run changes nothing (items, master, undo history)",
          b.call("item_chunks") == chunks0 and b.call("can_undo")["undo"] == undo0)

    # ---- apply (strength 1.0)
    res = fx.apply(b, plan)
    report["apply"] = {"applied": res["applied"], "skipped": res["skipped"]}
    n_acc = sum(1 for o in plan["ops"] if o["accept"])
    check("apply: every accepted op applied, rejected ones skipped", res["applied"] == n_acc and res["skipped"] == len(rejected),
          report["apply"])
    undo1 = b.call("can_undo")["undo"]
    check("one undo point for the whole run", undo1 == f"TK GLUE: fix {n_acc} flags", undo1)
    chunks1 = b.call("item_chunks")
    changed = {g for g in chunks0["items"] if chunks0["items"][g] != chunks1["items"].get(g)}
    accepted_items = {o["item_guid"] for o in plan["ops"] if o["accept"]}
    check("only items with accepted flags changed", changed <= accepted_items and changed, f"{len(changed)} changed, {len(accepted_items)} targeted")
    check("master track untouched", chunks0["master"] == chunks1["master"])
    unflagged = set(chunks0["items"]) - {o["item_guid"] for o in plan["ops"]}
    check("unflagged items untouched", all(chunks0["items"][g] == chunks1["items"][g] for g in unflagged), f"{len(unflagged)} items")

    # ---- before/after deviation stats (threshold-0 analysis measures everything)
    after = analyze(b, pitch_cents=0, timing_ms=0, min_conf=0, markers=False, mix=False, out=str(s8 / "after_full.json"),
                    log=lambda s: None)
    doc_after = json.loads((s8 / "after_full.json").read_text())
    note_t = {}   # current position of each (possibly moved) MIDI note; kept outside the plan
    for o in plan["ops"]:
        if o["kind"].startswith("midi"):
            notes = b.call("midi_notes", take_guid=o["take_guid"])["notes"]
            want_p = o["expect_pitch"] + o.get("delta_semitones", 0) if o["accept"] else o["expect_pitch"]
            note_t[o["id"]] = min((n["start_s"] for n in notes if n["pitch"] == want_p), key=lambda t: abs(t - _orig_t(sidecar, o["id"])))
    resid = residuals(doc_after, plan["ops"], note_t)
    stats = {}
    for kind in sorted({o["kind"] for o in plan["ops"]}):
        acc = [o for o in plan["ops"] if o["kind"] == kind and o["accept"]]
        rej = [o for o in plan["ops"] if o["kind"] == kind and not o["accept"]]
        before = [abs(o["deviation"]["value"]) for o in acc]
        aft = [abs(resid[o["id"]]) for o in acc]
        stats[kind] = {"n": len(acc), "before_median": float(np.median(before)) if before else None,
                       "after_median": float(np.median(aft)) if aft else None, "after_max": float(max(aft)) if aft else None,
                       "rejected_after": [round(resid[o["id"]], 2) for o in rej], "unit": acc[0]["deviation"]["unit"] if acc else ""}
    report["stats_strength_1"] = stats
    for kind, s in stats.items():
        print(f"  {kind:16} n={s['n']:2}  |dev| median before {s['before_median']}  after {s['after_median']}  (max {s['after_max']}) {s['unit']}")
    lim = {"stretch_marker": 15.0, "pitch_envelope": 20.0, "take_pitch": 20.0, "midi_note_move": 0.7, "midi_note_pitch": 0.0}
    for kind, s in stats.items():
        if s["n"]:
            check(f"{kind}: every fixed flag is now below the flag threshold ({lim[kind]} {s['unit']})", s["after_max"] < lim[kind] or lim[kind] == 0 and s["after_max"] == 0,
                  f"median {s['before_median']} -> {s['after_median']}, max after {s['after_max']}")
    rej = [o for o in plan["ops"] if not o["accept"]]
    report["rejected"] = [{"id": o["id"], "kind": o["kind"], "track": o["track"], "before": o["deviation"]["value"], "after": resid[o["id"]]} for o in rej]
    check("rejected flags are still there, unchanged",
          all(abs(resid[o["id"]] - o["deviation"]["value"]) <= max(2.0, 0.1 * abs(o["deviation"]["value"])) for o in rej), report["rejected"])

    # ---- full undo -> byte-identical project
    b.call("undo")
    b.call("save_project")
    shutil.copyfile(rpp, s8 / "C_after_undo.rpp")
    same = norm_rpp(ctl_rpp.read_bytes()) == norm_rpp(rpp.read_bytes())
    report["fix_undo_vs_before"] = _diff_lines(a_rpp, rpp)
    only_lanerec = all("LANEREC" in l for l in report["fix_undo_vs_before"])
    check("fix + one undo saves byte-identical to a plain REAPER edit + undo (save-timestamp field excepted)", same)
    check("vs the save before the fix, the only differences are REAPER's own default LANEREC lines (same as the control)",
          only_lanerec and report["fix_undo_vs_before"] == report["native_edit_undo_vs_before"],
          f"{len(report['fix_undo_vs_before'])} lines, e.g. {report['fix_undo_vs_before'][:1]}")
    check("after undo, every item and the master match the original", b.call("item_chunks") == chunks0)

    # ---- partial strength 0.5 (audio timing + MIDI timing) -> about half the correction
    plan5 = fx.make_plan(b, sidecar, 0.5, {"timing", "midi"})
    plan5["ops"] = [o for o in plan5["ops"] if o["kind"] in ("stretch_marker", "midi_note_move")]
    fx.dry_run(b, plan5)
    fx.apply(b, plan5)
    analyze(b, pitch_cents=0, timing_ms=0, min_conf=0, markers=False, mix=False, out=str(s8 / "after_half.json"), log=lambda s: None)
    doc_half = json.loads((s8 / "after_half.json").read_text())
    note_t5 = {}
    for o in plan5["ops"]:
        if o["kind"] == "midi_note_move":
            notes = b.call("midi_notes", take_guid=o["take_guid"])["notes"]
            note_t5[o["id"]] = min((n["start_s"] for n in notes if n["pitch"] == o["expect_pitch"]), key=lambda t: abs(t - _orig_t(sidecar, o["id"])))
    r5 = residuals(doc_half, plan5["ops"], note_t5)
    ratios = {k: [r5[o["id"]] / o["deviation"]["value"] for o in plan5["ops"] if o["kind"] == k] for k in ("stretch_marker", "midi_note_move")}
    report["strength_0_5_ratios"] = ratios
    med = {k: float(np.median(v)) for k, v in ratios.items() if v}
    check("strength 0.5 leaves about half the deviation (median ratio 0.4-0.6)", all(0.4 <= v <= 0.6 for v in med.values()), med)
    b.call("undo")
    b.call("save_project")
    shutil.copyfile(rpp, s8 / "C2_after_half_undo.rpp")
    report["half_undo_vs_control"] = _diff_lines(ctl_rpp, rpp)
    # REAPER adds/drops its default "LANEREC -1 -1 -1 0" track lines on each undo restore (the control shows its own
    # edit+undo does this too), so a second cycle can differ from the first in exactly those lines.
    check("undo of the 0.5 run: saved project differs from the control only in REAPER's LANEREC lines, all chunks identical",
          all("LANEREC -1 -1 -1 0" in l for l in report["half_undo_vs_control"]) and b.call("item_chunks") == chunks0,
          f"{len(report['half_undo_vs_control'])} LANEREC lines")

    report["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    (s8 / "step8_report.json").write_text(json.dumps(report, indent=1, default=str))
    npass = sum(ok for _, ok, _ in checks)
    print(f"\n{npass}/{len(checks)} checks pass", flush=True)
    return 0 if npass == len(checks) else 1


def _diff_lines(a: Path, b: Path) -> list[str]:
    import difflib
    la = norm_rpp(a.read_bytes()).decode("utf-8", "replace").splitlines()
    lb = norm_rpp(b.read_bytes()).decode("utf-8", "replace").splitlines()
    return [l for l in difflib.unified_diff(la, lb, lineterm="", n=0) if l[:1] in "+-" and not l.startswith(("+++", "---"))][:20]


def _orig_t(sidecar: dict, fid: str) -> float:
    return next(f["time_start_s"] for f in sidecar["flags"] if f["id"] == fid)


if __name__ == "__main__":
    sys.exit(main())
