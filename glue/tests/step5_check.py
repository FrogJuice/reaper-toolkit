"""Step 5 checker: scores TK Flag's exports from the hidden-REAPER run, compares them with the offline CLI,
and checks the functional results (jump, sidecar, state, realtime pass, replay, undo, 44.1 kHz).

Usage: step5_check.py <build/step5>   (expects fixtures/, cli/ and run/ inside). Exit 0 = all checks pass.
Writes <build/step5>/step5_report.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step5_eval as ev  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MONO = ("lead", "bass", "vocal")


def kv(path: Path) -> dict:
    d = {}
    if path.exists():
        for line in path.read_text(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                d[k] = v
    return d


def agreement(a: list[dict], b: list[dict]) -> float:
    """Fraction of flags in a that have a twin in b (same type, onset within 5 ms, value within 1 unit)."""
    if not a and not b:
        return 1.0
    used, hit = set(), 0
    for f in a:
        for j, g in enumerate(b):
            if j in used or g["type"] != f["type"]:
                continue
            if abs(ev.flag_onset(f) - ev.flag_onset(g)) < 0.005 and abs(f["value"] - g["value"]) < 1.0:
                used.add(j); hit += 1
                break
    return hit / max(len(a), len(b))


def main() -> int:
    s5 = Path(sys.argv[1])
    fix, run = s5 / "fixtures", s5 / "run"
    exp = run / "exports"
    res = kv(run / "flag_result.txt")
    schema = json.loads((ROOT / "shared" / "spec" / "analysis.v1.schema.json").read_text())
    truths = {p.name.replace(".truth.json", ""): json.loads(p.read_text()) for p in sorted(fix.glob("*.truth.json"))}
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))

    check("REAPER run finished", res.get("done") == "1", res.get("error", ""))

    # ---- render-pass exports: schema + scores
    plugin_results, missing, bad_schema = {}, [], []
    for name, truth in truths.items():
        p = exp / f"{name}.flags.json"
        if not p.exists():
            missing.append(name)
            continue
        doc = json.loads(p.read_text())
        try:
            jsonschema.validate(doc, schema)
        except jsonschema.ValidationError as e:
            bad_schema.append(f"{name}: {e.message[:80]}")
        plugin_results[name] = {"score": ev.score(truth, ev.norm_flags(doc)), "flags": ev.norm_flags(doc)}
    check("every fixture exported (render pass)", not missing, ",".join(missing))
    check("exports validate against tk.analysis v1 schema", not bad_schema, "; ".join(bad_schema[:3]))
    summ = ev.summarize({k: {"score": v["score"]} for k, v in plugin_results.items()})
    print("TK Flag in REAPER (render pass), defaults: pitch 20 c, timing 15 ms, min confidence 0.5, 1/16 grid")
    ev.print_summary(summ)
    bc = summ["by_case"]
    for case in MONO:
        if case in bc:
            p, t = bc[case]["pitch"], bc[case]["timing"]
            check(f"{case}: pitch precision/recall >= 90%", (p["precision"] or 0) >= 0.9 and (p["recall"] or 0) >= 0.9,
                  f"P={p['precision']} R={p['recall']}")
            check(f"{case}: timing precision >= 90%, recall >= 80%", (t["precision"] or 0) >= 0.9 and (t["recall"] or 0) >= 0.8,
                  f"P={t['precision']} R={t['recall']}")
    if "drums" in bc:
        d = bc["drums"]
        check("drums: no pitch flags shown", d["pitch"]["fp"] == 0, f"{d['pitch']['fp']} pitch flags")
        check("drums: timing precision >= 90%, recall >= 80%",
              (d["timing"]["precision"] or 0) >= 0.9 and (d["timing"]["recall"] or 0) >= 0.8,
              f"P={d['timing']['precision']} R={d['timing']['recall']}")
    if "chords" in bc:
        check("chords (polyphonic): no pitch flags shown at default confidence", bc["chords"]["pitch"]["fp"] == 0,
              f"{bc['chords']['pitch']['fp']} pitch flags")

    # ---- polyphonic labelling (from the CLI's raw events: same core)
    cli_scores = json.loads((s5 / "cli" / "step5_cli_scores.json").read_text())
    poly_on, poly_tot, low_found, low_planted = 0, 0, 0, 0
    for name in truths:
        if not name.startswith("chords"):
            continue
        doc = json.loads((s5 / "cli" / f"{name}.cli.json").read_text())
        poly_on += sum(1 for o in doc["onsets"] if o["poly"])
        poly_tot += len(doc["onsets"])
        a = cli_scores["files"][name]["accuracy"]
        low_found += a["poly_timing_found_low_conf"]
        low_planted += a["poly_timing_planted"]
    check("chords: >= 85% of onsets labelled polyphonic", poly_tot and poly_on / poly_tot >= 0.85, f"{poly_on}/{poly_tot}")
    check("chords: >= 85% of planted timing errors found, as low confidence", low_planted and low_found / low_planted >= 0.85,
          f"{low_found}/{low_planted}")

    # ---- plugin == CLI (same core; host block sizes and positions differ)
    agr = {}
    for name in plugin_results:
        cdoc = json.loads((s5 / "cli" / f"{name}.cli.json").read_text())
        agr[name] = round(agreement(ev.norm_flags(cdoc), plugin_results[name]["flags"]), 3)
    worst = min(agr.values()) if agr else 0
    check("plugin flags match the offline CLI (>= 95% per fixture)", worst >= 0.95, f"worst {worst}")

    # ---- functional checks
    try:
        jd = abs(float(res["jump_cursor"]) - float(res["jump_expected"]))
    except (KeyError, ValueError):
        jd = 1e9
    check("jump to flag #3 moves the edit cursor to its start", jd < 1e-3 and float(res.get("jump_expected", -1)) > 0,
          f"cursor {res.get('jump_cursor')} expected {res.get('jump_expected')}")
    try:
        jd2 = abs(float(res["jump2_cursor"]) - float(res["jump2_expected"]))
    except (KeyError, ValueError):
        jd2 = 1e9
    check("a second jump (flag #7) works too", jd2 < 1e-3, f"cursor {res.get('jump2_cursor')} expected {res.get('jump2_expected')}")
    check("Clear empties the live list", res.get("clear_notes_after") == "0", res.get("clear_notes_after", ""))
    sb, sw, sh = (int(res.get(k, -99)) for k in ("sidecar_shown_before", "sidecar_shown_with", "sidecar_shown_hidden"))
    check("GLUE sidecar loads this track's 2 flags (ignores the other track's)",
          res.get("sidecar_loaded") == "1" and sw == sb + 2 and res.get("sidecar_other") == "1",
          f"before {sb} with {sw}, other-track flags {res.get('sidecar_other')}")
    check("'Show GLUE flags' off hides them", sh == sb, f"hidden {sh}")
    check("removing the sidecar unloads it", res.get("sidecar_removed") == "1")
    check("state round trip (FX copied to another track keeps the flag list)",
          res.get("state_orig_shown") == res.get("state_copy_shown") and res.get("state_orig_notes") == res.get("state_copy_notes")
          and int(res.get("state_orig_shown", 0)) > 0,
          f"shown {res.get('state_orig_shown')} vs {res.get('state_copy_shown')}, notes {res.get('state_orig_notes')} vs {res.get('state_copy_notes')}")
    check("playback pass adds no undo points (a marker set just before is still the latest)",
          res.get("undo_before") == "TK step5 marker" and res.get("undo_after") == "TK step5 marker",
          f"{res.get('undo_before')!r} -> {res.get('undo_after')!r}")
    check("control: a parameter edit does replace the marker", res.get("undo_control") not in (None, "TK step5 marker"),
          repr(res.get("undo_control")))
    src = "".join((ROOT / "plugins" / "flag" / f).read_text() for f in ("FlagProcessor.cpp", "FlagEditor.cpp"))
    check("plugin source never writes parameters to the host", "setValueNotifyingHost" not in src and "beginChangeGesture" not in src)

    extra = {}
    for tag in ("lead_s1.realtime", "lead_s1.44k", "lead_s1.replay"):
        p = exp / f"{tag}.flags.json"
        if not p.exists():
            check(f"{tag} exported", False)
            continue
        flags = ev.norm_flags(json.loads(p.read_text()))
        sc = ev.score(truths["lead_s1"], flags)
        pp, pr_ = ev.pr(sc["pitch"]); tp, tr_ = ev.pr(sc["timing"])
        extra[tag] = {"pitch": {"precision": pp, "recall": pr_, **sc["pitch"]}, "timing": {"precision": tp, "recall": tr_, **sc["timing"]},
                      "n_flags": len(flags), "agreement_with_render": round(agreement(plugin_results["lead_s1"]["flags"], flags), 3)}
        extra[tag]["_flags"] = flags
    if "lead_s1.realtime" in extra:
        e = extra["lead_s1.realtime"]
        check("realtime playback pass: pitch P/R >= 90%, timing P >= 90% R >= 80%",
              (e["pitch"]["precision"] or 0) >= 0.9 and (e["pitch"]["recall"] or 0) >= 0.9
              and (e["timing"]["precision"] or 0) >= 0.9 and (e["timing"]["recall"] or 0) >= 0.8,
              f"pitch {e['pitch']['precision']}/{e['pitch']['recall']} timing {e['timing']['precision']}/{e['timing']['recall']}")
        check("realtime pass matches the render pass (>= 95%)", e["agreement_with_render"] >= 0.95, str(e["agreement_with_render"]))
    if "lead_s1.realtime" in extra and "lead_s1.replay" in extra:
        a, b = extra["lead_s1.realtime"]["_flags"], extra["lead_s1.replay"]["_flags"]
        na = sum(1 for f in a if f["t0"] < 4.4); nb = sum(1 for f in b if f["t0"] < 4.4)
        check("replaying 0-5 s replaces those flags (no duplicates)", na == nb and abs(len(a) - len(b)) <= 1,
              f"first 4.4 s: {na} -> {nb}; total {len(a)} -> {len(b)}")
    if "lead_s1.44k" in extra:
        e = extra["lead_s1.44k"]
        check("44.1 kHz project: pitch P/R >= 90%, timing P >= 90% R >= 80%",
              (e["pitch"]["precision"] or 0) >= 0.9 and (e["pitch"]["recall"] or 0) >= 0.9
              and (e["timing"]["precision"] or 0) >= 0.9 and (e["timing"]["recall"] or 0) >= 0.8,
              f"pitch {e['pitch']['precision']}/{e['pitch']['recall']} timing {e['timing']['precision']}/{e['timing']['recall']}")
    for v in extra.values():
        v.pop("_flags", None)

    render_secs = {k[len("render_sec_"):]: float(v) for k, v in res.items() if k.startswith("render_sec_")}
    report = {"plugin_render": summ, "cli": cli_scores["summary"], "plugin_vs_cli_agreement": agr, "extra_passes": extra,
              "render_seconds": render_secs, "reaper_result": res,
              "checks": [{"name": n, "pass": ok, "detail": d} for n, ok, d in checks]}
    (s5 / "step5_report.json").write_text(json.dumps(report, indent=1, default=str))
    print()
    for tag, e in extra.items():
        print(f"{tag:18} pitch P/R {ev.fmt(e['pitch']['precision'])}/{ev.fmt(e['pitch']['recall'])}  "
              f"timing P/R {ev.fmt(e['timing']['precision'])}/{ev.fmt(e['timing']['recall'])}  agreement with render {e['agreement_with_render']}")
    print()
    for n, ok, d in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {n}" + (f"  ({d})" if d else ""))
    npass = sum(ok for _, ok, _ in checks)
    print(f"\n{npass}/{len(checks)} checks pass")
    return 0 if npass == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
