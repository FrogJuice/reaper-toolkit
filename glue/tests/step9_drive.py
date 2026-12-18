"""Step 9 driver (integration): FLAG shows GLUE's flags; FLAG's nudge buttons make native, one-undo-step edits;
TK Master requests a GLUE full-mix analysis and learns from it. Runs against a hidden REAPER with the bridge.
Usage: step9_drive.py <build/step9>. Exit 0 = all checks pass."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
from tk_glue import watch  # noqa: E402
from tk_glue.bridge import Bridge  # noqa: E402
from tk_glue.project import analyze  # noqa: E402

FLAG = "TK Flag"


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
    s9 = Path(sys.argv[1])
    status_dir = s9 / "run" / "status"
    checks, report = [], {}

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), str(detail)))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)

    b.wait_ready(120)
    tracks = {t["name"]: t for t in b.call("list_tracks")}

    def st(name):
        p = status_dir / f"flag-status-{tracks[name]['guid'].strip('{}')}.json"
        for _ in range(20):
            try:
                return json.loads(p.read_text())
            except (FileNotFoundError, json.JSONDecodeError, PermissionError):
                time.sleep(0.1)
        return {}

    def wait(name, cond, timeout=20.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            s = st(name)
            if s and cond(s):
                return s
            time.sleep(0.25)
        return st(name)

    def fxp(name, param, value=None, fx=FLAG):
        g = "master" if name == "master" else tracks[name]["guid"]
        return b.call("fx_param", track_guid=g, fx_name=fx, param=param, **({} if value is None else {"value": value}))

    def chunks():
        return b.call("item_chunks")

    # ---- FLAG analyses a render pass (Lead audio); MIDI tracks are read directly
    b.call("render_mix", dir=str((s9 / "run" / "renders")).replace("\\", "/"))
    s = wait("Lead", lambda s: s.get("n_audio_timing", 0) + s.get("n_audio_pitch", 0) > 0)
    check("FLAG flagged the Lead during the render pass", s.get("n_audio_timing", 0) > 0 and s.get("n_audio_pitch", 0) > 0,
          {k: v for k, v in s.items() if k.startswith("n_")})

    # ---- GLUE analysis -> sidecar -> FLAG shows GLUE's flags (MIDI duplicates of FLAG's own rows hidden)
    rep = analyze(b, markers=False, mix=False, log=lambda s: None)
    sl = wait("Synth Lead", lambda s: s.get("n_glue_clash", 0) > 0)
    ky = wait("Keys", lambda s: s.get("n_glue_clash", 0) > 0)
    ld = wait("Lead", lambda s: s.get("n_glue_pitch", 0) + s.get("n_glue_timing", 0) > 0)
    report["after_glue"] = {"Synth Lead": {k: v for k, v in sl.items() if k.startswith("n_") or k == "glue_dup_hidden"},
                            "Keys": {k: v for k, v in ky.items() if k.startswith("n_")},
                            "Lead": {k: v for k, v in ld.items() if k.startswith("n_")}}
    check("FLAG shows GLUE's audio flags on the Lead", ld.get("n_glue_pitch", 0) > 0 and ld.get("n_glue_timing", 0) > 0,
          report["after_glue"]["Lead"])
    check("FLAG shows GLUE's clashes on Synth Lead and Keys", sl.get("n_glue_clash") == 5 and ky.get("n_glue_clash") == 5,
          (sl.get("n_glue_clash"), ky.get("n_glue_clash")))
    check("GLUE MIDI flags that duplicate FLAG's own exact MIDI flags are shown once",
          sl.get("glue_dup_hidden") == 13 and not sl.get("n_glue_timing") and not sl.get("n_glue_out_of_key")
          and sl.get("n_midi_timing") == 8 and sl.get("n_midi_out_of_key") == 5, report["after_glue"]["Synth Lead"])

    # ---- nudges
    def pick(name, pred):
        return next((r for r in st(name).get("rows", []) if pred(r)), None)

    def nudge(name, row, *, preview=True):
        n0 = st(name).get("nudges", 0)
        fxp(name, "Preview nudge flag #", 0); fxp(name, "Apply nudge flag #", 0)
        time.sleep(0.3)
        t0 = st(name).get("nudge_text", "")
        if preview:
            fxp(name, "Preview nudge flag #", row["i"] / 9999)
            wait(name, lambda s: s.get("nudge_text", "") != t0, 5)   # wait for THIS preview's text
        pv = st(name).get("nudge_text", "")
        fxp(name, "Apply nudge flag #", row["i"] / 9999)
        s2 = wait(name, lambda s: s.get("nudges", 0) > n0 or s.get("nudge_text", "") != pv, 5)
        return pv, s2.get("nudge_text", ""), s2.get("nudges", 0) > n0

    c0 = chunks()
    lead_item = tracks["Lead"]["items"][0]["guid"]
    row = pick("Lead", lambda r: r["src"] == "live" and r["type"] == "timing")
    pv, txt, applied = nudge("Lead", row, preview=False)
    check("apply without a preview is refused", not applied and "Preview this nudge first" in txt and chunks() == c0, txt)

    results = {}
    cases = [("Lead", "live timing", lambda r: r["src"] == "live" and r["type"] == "timing", ("Stretch marker",)),
             ("Lead", "live pitch", lambda r: r["src"] == "live" and r["type"] == "pitch", ("Pitch envelope", "Take pitch")),
             ("Lead", "GLUE timing", lambda r: r["src"] == "glue" and r["type"] == "timing", ("Stretch marker",)),
             ("Lead", "GLUE pitch", lambda r: r["src"] == "glue" and r["type"] == "pitch", ("Pitch envelope", "Take pitch")),
             ("Synth Lead", "MIDI timing", lambda r: r["src"] == "midi" and r["type"] == "timing", ("Move MIDI note",)),
             ("Synth Lead", "MIDI out-of-key", lambda r: r["src"] == "midi" and r["type"] == "out_of_key", ("Transpose MIDI note",))]
    for name, label, pred, words in cases:
        row = pick(name, pred)
        if row is None:
            check(f"nudge {label}: a flag to nudge exists", False)
            continue
        before = chunks()
        n_midi_before = st(name).get(f"n_midi_{row['type']}", 0)
        pv, txt, applied = nudge(name, row)
        sx = st(name)
        print(f"    asked row {row['i']} ({row['type']}/{row['src']} t0={row['t0']:.3f}); plugin previewed row {sx.get('nudge_last_row')}, "
              f"param preview={sx.get('nudge_param_preview')} apply={sx.get('nudge_param_apply')}", flush=True)
        after = chunks()
        changed = {g for g in before["items"] if before["items"][g] != after["items"].get(g)}
        undo = b.call("can_undo")["undo"]
        time.sleep(0.8)
        n_midi_after = st(name).get(f"n_midi_{row['type']}", 0)
        b.call("undo")
        restored = chunks() == before
        results[label] = {"preview": pv, "result": txt, "changed": len(changed), "undo": undo, "restored": restored}
        ok = (applied and pv.startswith("Preview (nothing changed yet): " + words[0][:0]) and any(w in pv for w in words)
              and changed == {row["item"]} and after["master"] == before["master"]
              and undo == f"TK Flag: nudge {row['type']} on {name}" and restored)
        if row["src"] == "midi":
            ok = ok and n_midi_after == n_midi_before - 1
        check(f"nudge {label}: preview listed, applied to that item only, one undo step, undo restores", ok,
              f"{pv[:70]} | changed {len(changed)} | {undo} | restored {restored}"
              + (f" | MIDI flags {n_midi_before}->{n_midi_after}" if row["src"] == "midi" else ""))
    report["nudges"] = results
    ls = st("Lead")
    check("undoing a nudge keeps FLAG's playback flags (REAPER restores the plugin's own state on undo)",
          ls.get("n_audio_timing") == 9 and ls.get("n_audio_pitch") == 5 and ls.get("undo_restores_kept_flags", 0) > 0,
          {k: ls.get(k) for k in ("n_audio_timing", "n_audio_pitch", "undo_restores_kept_flags")})
    tl = b.call("list_tracks")
    check("after all undos: no stretch markers left, take pitch 0", all(it.get("stretch_markers", 0) == 0 and abs(it.get("pitch", 0)) < 1e-9
                                                                     for t in tl for it in t["items"]))

    # ---- TK Master requests a GLUE full-mix analysis
    side = Path(rep["sidecar"])
    n_flags = len(json.loads(side.read_text())["flags"])
    fxp("master", "Learn from GLUE mix analysis (0->1)", 1, fx="TK Master")
    info = b.call("project_info")
    req = Path(info["path"]).with_name(Path(info["path"]).stem + ".tk-request.json")
    t0 = time.time()
    while not req.exists() and time.time() - t0 < 10:
        time.sleep(0.2)
    check("TK Master wrote a request file next to the project", req.exists(), req)
    rid = json.loads(req.read_text())["id"] if req.exists() else None
    served = watch.serve_once(b, log=lambda s: None)
    check("GLUE watcher answered it (render + analysis, request file removed)", served == rid and not req.exists(), served)
    doc = json.loads(side.read_text())
    schema = json.loads((ROOT / "shared/spec/analysis.v1.schema.json").read_text())
    try:
        jsonschema.validate(doc, schema); valid = True
    except jsonschema.ValidationError as e:
        valid = False; print(e.message[:200])
    check("sidecar keeps the flags, gains mix_stats + mix_request_id, still schema-valid",
          valid and doc.get("mix_request_id") == rid and len(doc["flags"]) == n_flags and "mix_stats" in doc)
    t0 = time.time()
    status = None
    while time.time() - t0 < 10:
        status = fxp("master", "Status", fx="TK Master")
        if status["text"].strip() == "1":
            break
        time.sleep(0.3)
    check("TK Master learned from GLUE's analysis (status: learned)", status and status["text"].strip() == "1", status)
    fxp("master", "Learn from GLUE mix analysis (0->1)", 0, fx="TK Master")
    report["mix_lufs"] = doc["mix_stats"]["loudness"]["integrated_lufs"]

    report["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    (s9 / "step9_report.json").write_text(json.dumps(report, indent=1, default=str))
    npass = sum(ok for _, ok, _ in checks)
    print(f"\n{npass}/{len(checks)} checks pass", flush=True)
    return 0 if npass == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
