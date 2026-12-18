"""Step 7 driver: GLUE analyses the test project in a running hidden REAPER through the bridge, then checks.
Usage: step7_drive.py <build/step7> (TK_BRIDGE_DIR must point at the bridge folder). Exit 0 = all checks pass."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import step5_eval as ev  # noqa: E402
from tk_glue.bridge import Bridge  # noqa: E402
from tk_glue.project import analyze  # noqa: E402

SPQ = 0.6


def midi_score(planted, flags, typ):
    hit, fp = set(), 0
    for f in flags:
        if f["type"] != typ:
            continue
        m = None
        for i, p in enumerate(planted):
            t_p = p["qn"] * SPQ + (p.get("ms", 0) / 1000 if typ == "timing" else 0)
            if i not in hit and abs(f["time_start_s"] - t_p) < 0.001 and (typ != "timing" or abs(f["deviation"]["value"] - p["ms"]) < 0.5):
                m = i
                break
        if m is None:
            fp += 1
        else:
            hit.add(m)
    return {"tp": len(hit), "fp": fp, "fn": len(planted) - len(hit)}


def main() -> int:
    b = Bridge(timeout=900)
    try:
        return run(b)
    finally:
        try:
            b.call("quit", timeout=10)   # always close the test REAPER, even after a crash
        except Exception:
            pass


def run(b) -> int:
    s7 = Path(sys.argv[1])
    fix = s7 / "fixtures"
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), str(detail)))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)

    b.wait_ready(120)
    check("bridge answers", b.call("ping")["version"] == 1)
    info = b.call("project_info")
    tracks = b.call("list_tracks")
    check("list_tracks: 7 tracks with items", len(tracks) == 7 and all(t["items"] for t in tracks), [t["name"] for t in tracks])
    tm = b.call("tempo_map")
    check("tempo map: 100 BPM", abs(info["tempo_bpm"] - 100) < 1e-9, tm)
    pre_render = b.call("render_settings")
    pre_undo = b.call("can_undo")

    t0 = time.time()
    rep = analyze(b, markers=False, markers_dry_run=True, mix=True, log=lambda s: None)
    report = {"analyze": rep, "seconds": round(time.time() - t0, 1)}
    print(f"analysis took {report['seconds']} s", flush=True)

    # ---- read-only: settings, selection, undo history, no markers after a dry run
    post_render = b.call("render_settings")
    check("render settings and track selection restored after rendering stems", post_render == pre_render,
          {k: (pre_render[k], post_render[k]) for k in pre_render if pre_render[k] != post_render[k]})
    check("analysis (with marker dry run) adds no undo point", b.call("can_undo") == pre_undo, b.call("can_undo"))
    mk = [m for m in b.call("list_markers") if m["name"].startswith("TK ")]
    check("marker dry run lists changes but places none", not mk and rep["markers"]["dry_run"] and rep["markers"]["add"] > 0,
          f"{rep['markers']['add']} would be added; {len(mk)} present")
    check("stems and mix render deleted after analysis", rep["stems_deleted"] and rep["mix_deleted"] and not Path(rep["stem_dir"]).exists())

    # ---- sidecar
    side = Path(rep["sidecar"])
    doc = json.loads(side.read_text())
    schema = json.loads((ROOT / "shared/spec/analysis.v1.schema.json").read_text())
    try:
        jsonschema.validate(doc, schema); ok = True; msg = ""
    except jsonschema.ValidationError as e:
        ok, msg = False, e.message[:150]
    check("sidecar validates against tk.analysis v1", ok, msg)
    check("sidecar next to the .rpp", side.parent == Path(info["path"]).parent and side.name == "step7test.tk-analysis.json", side)
    ts_schema = json.loads((ROOT / "shared/spec/track_stats.v1.schema.json").read_text())
    try:
        jsonschema.validate(doc.get("mix_stats", {}), ts_schema); ok = "mix_stats" in doc; msg = ""
    except jsonschema.ValidationError as e:
        ok, msg = False, e.message[:150]
    check("full-mix analysis for MASTER (mix_stats, tk.track_stats v1)", ok, msg or f"LUFS {doc.get('mix_stats', {}).get('loudness', {}).get('integrated_lufs')}")
    flags = [f for f in doc["flags"] if not f.get("detail", {}).get("low_confidence")]
    check("every flag has track GUID + item/take GUID", all(f.get("item_guid") and f.get("take_guid") for f in doc["flags"]),
          sum(1 for f in doc["flags"] if not f.get("item_guid")))

    # ---- audio tracks vs truth
    scores = {}
    for name in ("lead", "bass", "drums", "pad"):
        truth = json.loads((fix / f"{name}.truth.json").read_text())
        tn = name.capitalize()
        fl = [{"type": f["type"], "t0": f["time_start_s"], "t1": f["time_end_s"], "value": f["deviation"]["value"]}
              for f in flags if f.get("track_name") == tn and f["type"] in ("pitch", "timing")]
        sc = ev.score(truth, fl)
        scores[tn] = {k: {**sc[k], "precision": ev.pr(sc[k])[0], "recall": ev.pr(sc[k])[1]} for k in ("pitch", "timing")}
        scores[tn]["analysis"] = rep["tracks"].get(tn)
        print(f"  {tn:6} pitch {sc['pitch']}  timing {sc['timing']}  poly={rep['tracks'].get(tn, {}).get('poly')}", flush=True)
    report["audio_scores"] = scores
    for tn, sc in scores.items():
        p, t = sc["pitch"], sc["timing"]
        if tn != "Drums":
            check(f"{tn}: pitch precision >= 90%, recall >= 80%", (p["precision"] or 0) >= 0.9 and (p["recall"] or 0) >= 0.8,
                  f"P={p['precision']} R={p['recall']}")
        else:
            check("Drums: no pitch flags", p["fp"] == 0, p)
        check(f"{tn}: timing precision >= 90%, recall >= 80%", (t["precision"] or 0) >= 0.9 and (t["recall"] or 0) >= 0.8,
              f"P={t['precision']} R={t['recall']}")
    check("Pad detected as polyphonic, the others as monophonic",
          rep["tracks"].get("Pad", {}).get("poly") and not any(rep["tracks"].get(n, {}).get("poly", True) for n in ("Lead", "Bass", "Drums")),
          {n: rep["tracks"].get(n) for n in ("Lead", "Pad")})
    check("audio stems rendered", all("error" not in rep["tracks"].get(n, {"error": 1}) for n in ("Lead", "Bass", "Drums", "Pad")),
          rep.get("stem_listing"))

    # ---- MIDI tracks vs Step 6 truth
    mt = json.loads((fix / "midi" / "truth.json").read_text())
    names = {"Lead": "Synth Lead", "Bass": "Synth Bass", "Keys": "Keys"}
    midi_scores = {}
    for src, tn in names.items():
        pl = [p for p in mt["planted"] if p["track"] == src]
        fl = [f for f in doc["flags"] if f.get("track_name") == tn and f.get("source") == "midi"]
        midi_scores[tn] = {typ: midi_score([p for p in pl if p["type"] == typ], fl, typ) for typ in ("timing", "out_of_key")}
        midi_scores[tn]["clash"] = sum(1 for f in fl if f["type"] == "clash")
    report["midi_scores"] = midi_scores
    exact = all(s[t]["fp"] == 0 and s[t]["fn"] == 0 for s in midi_scores.values() for t in ("timing", "out_of_key"))
    check("MIDI tracks: off-grid + out-of-key exact on all three tracks", exact, midi_scores)
    nclash = sum(1 for p in mt["planted"] if p["type"] == "clash")
    check("MIDI clashes: one flag on Synth Lead and one on Keys per planted clash",
          midi_scores["Synth Lead"]["clash"] == nclash and midi_scores["Keys"]["clash"] == nclash and midi_scores["Synth Bass"]["clash"] == 0,
          {k: v["clash"] for k, v in midi_scores.items()})
    check("key detected: E minor", rep["key"]["name"] == "E minor", rep["key"])

    # ---- markers for real: exactly one undo point; undo removes them
    ml = rep["markers"]
    n_expected = ml["add"]
    res = b.call("set_markers", markers=_marker_list(doc), undo_name=f"TK GLUE: {n_expected} flag markers")
    mk = [m for m in b.call("list_markers") if m["name"].startswith("TK ")]
    undo = b.call("can_undo")["undo"]
    check("markers placed (one per shown flag), coloured, regions for notes", len(mk) == n_expected and all(m["color"] for m in mk)
          and any(m["isrgn"] for m in mk), f"{len(mk)} of {n_expected}")
    check("placing markers is ONE undo point", undo.startswith("TK GLUE"), undo)
    b.call("undo")
    mk2 = [m for m in b.call("list_markers") if m["name"].startswith("TK ")]
    check("one undo removes all of them", not mk2, len(mk2))
    report["marker_example"] = mk[:3]

    report["checks"] = [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]
    (s7 / "step7_report.json").write_text(json.dumps(report, indent=1, default=str))
    npass = sum(ok for _, ok, _ in checks)
    print(f"\n{npass}/{len(checks)} checks pass", flush=True)
    return 0 if npass == len(checks) else 1


def _marker_list(doc):
    from tk_glue.project import marker_list
    return marker_list(doc["flags"])


if __name__ == "__main__":
    sys.exit(main())
