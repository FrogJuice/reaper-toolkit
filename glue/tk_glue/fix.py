"""GLUE auto-fix (Step 8): fix ONLY flagged items, at a partial strength, non-destructively, ONE undo step per run,
dry run first, per-flag accept/reject.

  python -m tk_glue.fix plan --strength 0.7 [--types timing,pitch,midi] [--reject g0003,g0010] [--min-conf 0.5]
      -> <project>.tk-fixplan.json (every op has "accept": true/false; edit the file to accept/reject)
  python -m tk_glue.fix dry-run     -> REAPER validates every op and lists the changes; nothing is changed
  python -m tk_glue.fix apply       -> refuses unless the SAME plan passed a dry run; then one undo point
                                       ("TK GLUE: fix N flags"); sidecar statuses -> fixed / rejected

Edits (performed by the bridge, glue/bridge/tk_bridge_fix.lua):
  audio timing  -> stretch marker at the onset moved toward the grid, anchors either side (only that note moves)
  audio pitch   -> take pitch envelope bump over the note (take pitch if the note fills the item)
  MIDI timing   -> move that note; MIDI out-of-key -> transpose that note to the nearest in-key pitch
Not fixed automatically (listed as manual): polyphonic pitch (one voice of a chord can't be retuned
non-destructively), clashes (which note is "wrong" is a musical decision), low-confidence flags.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .bridge import Bridge


def _ops_hash(ops: list[dict]) -> str:
    return hashlib.sha1(json.dumps(ops, sort_keys=True).encode()).hexdigest()


def make_plan(b: Bridge, sidecar: dict, strength: float, types: set[str] | None = None, min_conf: float = 0.5,
              reject: set[str] | None = None) -> dict:
    """types: subset of {"timing", "pitch", "midi"}; reject: flag ids to keep as rejected."""
    if not 0 < strength <= 1:
        raise ValueError("strength must be in (0, 1]")
    types = types or {"timing", "pitch", "midi"}
    reject = reject or set()
    tracks = b.call("list_tracks")
    items = {it["guid"]: (tr, it) for tr in tracks for it in tr["items"]}
    midi_cache: dict[str, dict] = {}
    ops, manual = [], []
    for f in sidecar["flags"]:
        if f.get("status", "open") not in ("open", "accepted"):
            continue
        fid, fix, src = f["id"], f.get("suggested_fix", {"kind": "none"}), f.get("source", "")
        low = f.get("detail", {}).get("low_confidence") or f["confidence"] < min_conf
        why = None
        if fix["kind"] == "none":
            why = "no automatic fix for this kind of flag" + (" (polyphonic pitch)" if src == "audio_poly" and f["type"] == "pitch" else "")
        elif low:
            why = "below minimum confidence"
        elif f.get("item_guid") not in items:
            why = "item not found in the project"
        kind_group = "midi" if src == "midi" else f["type"]
        if why is None and kind_group not in types:
            why = f"type {kind_group} not selected"
        if why:
            manual.append({"id": fid, "type": f["type"], "track": f.get("track_name"), "time_s": f["time_start_s"], "reason": why})
            continue
        tr, it = items[f["item_guid"]]
        op = {"id": fid, "accept": fid not in reject, "track": tr["name"], "type": f["type"],
              "item_guid": f["item_guid"], "take_guid": f.get("take_guid", it.get("take_guid")),
              "deviation": f["deviation"], "strength": strength}
        k = fix["kind"]
        if k == "stretch_marker":
            op.update({"kind": "stretch_marker", "onset_s": f["detail"]["onset_s"], "shift_s": fix["amount"] * strength,
                       "window_s": 0.12})
        elif k in ("pitch_envelope", "take_pitch"):
            fills = (f["time_start_s"] - it["pos"] < 0.05) and (it["pos"] + it["len"] - f["time_end_s"] < 0.05)
            op.update({"kind": "take_pitch" if fills else "pitch_envelope", "t0": f["time_start_s"], "t1": f["time_end_s"],
                       "semitones": round(fix["amount"] * strength, 5)})
        elif k in ("midi_note_move", "midi_note_pitch"):
            tg = op["take_guid"]
            if tg not in midi_cache:
                midi_cache[tg] = b.call("midi_notes", take_guid=tg)
            notes = midi_cache[tg]["notes"]
            idx = fix["midi_note_index"]
            n = notes[idx] if 0 <= idx < len(notes) else None
            if n is None:
                manual.append({"id": fid, "type": f["type"], "track": tr["name"], "time_s": f["time_start_s"], "reason": "note not found"})
                continue
            op.update({"index": idx, "expect_pitch": n["pitch"], "expect_start_ppq": n["start_ppq"]})
            if k == "midi_note_move":
                op.update({"kind": "midi_note_move", "delta_ppq": round(fix["amount"] * strength)})
            else:
                if strength < 0.5:
                    manual.append({"id": fid, "type": f["type"], "track": tr["name"], "time_s": f["time_start_s"],
                                   "reason": "out-of-key notes move by whole semitones: needs strength >= 0.5"})
                    continue
                op.update({"kind": "midi_note_pitch", "delta_semitones": int(fix["amount"])})
        else:
            manual.append({"id": fid, "type": f["type"], "track": tr["name"], "time_s": f["time_start_s"], "reason": f"unknown fix {k}"})
            continue
        ops.append(op)
    # stretch markers on the same take must not overlap: shrink windows to half the gap
    by_take: dict[str, list[dict]] = {}
    for op in ops:
        if op["kind"] == "stretch_marker":
            by_take.setdefault(op["take_guid"], []).append(op)
    for lst in by_take.values():
        lst.sort(key=lambda o: o["onset_s"])
        for a, c in zip(lst, lst[1:]):
            half = (c["onset_s"] - a["onset_s"]) / 2 - 0.005
            a["window_s"] = min(a["window_s"], half)
            c["window_s"] = min(c["window_s"], half)
    return {"format": "tk.fixplan", "version": 1, "strength": strength, "types": sorted(types), "ops": ops,
            "manual": manual, "dry_run_ok": None}


def dry_run(b: Bridge, plan: dict) -> dict:
    res = b.call("apply_fixes", ops=plan["ops"], dry_run=True)
    ok = not any(r["status"] in ("invalid", "error") for r in res["ops"])
    plan["dry_run_ok"] = _ops_hash(plan["ops"]) if ok else None
    return res


def apply(b: Bridge, plan: dict) -> dict:
    if plan.get("dry_run_ok") != _ops_hash(plan["ops"]):
        raise RuntimeError("run a dry run of this exact plan first (the plan changed or the dry run reported problems)")
    n = sum(1 for o in plan["ops"] if o.get("accept", True))
    return b.call("apply_fixes", ops=plan["ops"], dry_run=False, undo_name=f"TK GLUE: fix {n} flags")


def mark_sidecar(sidecar: dict, plan: dict, result: dict) -> dict:
    st = {r["id"]: r["status"] for r in result["ops"]}
    for f in sidecar["flags"]:
        s = st.get(f["id"])
        if s == "applied":
            f["status"] = "fixed"
        elif s == "rejected":
            f["status"] = "rejected"
    return sidecar


def _paths(b: Bridge) -> tuple[Path, Path]:
    info = b.call("project_info")
    rpp = Path(info["path"])
    return rpp.with_name(rpp.stem + ".tk-analysis.json"), rpp.with_name(rpp.stem + ".tk-fixplan.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tk_glue.fix")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--strength", type=float, required=True)
    p.add_argument("--types", default="timing,pitch,midi")
    p.add_argument("--reject", default="")
    p.add_argument("--min-conf", type=float, default=0.5)
    sub.add_parser("dry-run")
    sub.add_parser("apply")
    a = ap.parse_args(argv)
    b = Bridge()
    b.wait_ready(10)
    side_p, plan_p = _paths(b)
    if a.cmd == "plan":
        plan = make_plan(b, json.loads(side_p.read_text()), a.strength, set(a.types.split(",")), a.min_conf,
                         set(x for x in a.reject.split(",") if x))
        plan_p.write_text(json.dumps(plan, indent=1))
        for o in plan["ops"]:
            print(f"{'ACCEPT' if o['accept'] else 'reject'} {o['id']} {o['track']:12} {o['kind']:16} {o['deviation']}")
        for m in plan["manual"]:
            print(f"manual {m['id']} {m.get('track') or '':12} {m['type']:10} {m['reason']}")
        print(f"-> {plan_p}  (edit \"accept\" per op, then: python -m tk_glue.fix dry-run)")
        return 0
    plan = json.loads(plan_p.read_text())
    if a.cmd == "dry-run":
        res = dry_run(b, plan)
        plan_p.write_text(json.dumps(plan, indent=1))
        for r in res["ops"]:
            print(f"{r['status']:12} {r['id']} {r.get('change') or r.get('error') or ''}")
        print("dry run OK: python -m tk_glue.fix apply" if plan["dry_run_ok"] else "dry run found problems: nothing can be applied")
        return 0 if plan["dry_run_ok"] else 1
    res = apply(b, plan)
    side = mark_sidecar(json.loads(side_p.read_text()), plan, res)
    side_p.write_text(json.dumps(side, indent=1))
    print(f"applied {res['applied']}, skipped {res['skipped']} (one undo step: REAPER Edit > Undo)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
