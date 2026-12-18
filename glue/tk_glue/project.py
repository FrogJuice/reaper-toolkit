"""GLUE v1 project analysis through the REAPER bridge (Step 7). Read-only except the "TK ..." markers it places
(one undo point, removable, dry-run available).

  python -m tk_glue.project analyze [--no-markers] [--markers-dry-run] [--no-mix] [--pitch 20] [--timing 15]
                                    [--min-conf 0.5] [--grid 4] [--key auto|"E minor"] [--out sidecar.json]
  python -m tk_glue.project tracks          # list tracks, items, tempo map (JSON)

Writes <project>.tk-analysis.json next to the .rpp (tk.analysis v1): flags for every track (audio: pitch,
timing; MIDI: timing, out_of_key, clash) plus the full-mix stats for MASTER (mix_stats).
Audio stems are rendered to a temp folder and deleted when the analysis finishes (also on errors).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import midi_analysis as ma
from .bridge import Bridge

COLORS = {"pitch": (230, 160, 64), "timing": (74, 168, 224), "out_of_key": (154, 124, 224), "clash": (224, 80, 80)}


def _item_at(track: dict, t: float) -> dict | None:
    for it in track["items"]:
        if it["pos"] - 1e-6 <= t < it["pos"] + it["len"]:
            return it
    return None


def analyze(b: Bridge, pitch_cents=20.0, timing_ms=15.0, min_conf=0.5, grid=4.0, key="auto", markers=True,
            markers_dry_run=False, mix=True, out: str | None = None, log=print) -> dict:
    t_start = time.time()
    info = b.call("project_info")
    tracks = b.call("list_tracks")
    tempo = b.call("tempo_map")
    flags: list[dict] = []
    report = {"tracks": {}, "timing_s": {}}

    # ---------------- MIDI tracks: notes straight from REAPER (exact)
    midi_tracks: dict[str, list[ma.Note]] = {}
    for tr in tracks:
        notes = []
        for it in tr["items"]:
            if it.get("is_midi") and not it["muted"]:
                r = b.call("midi_notes", take_guid=it["take_guid"])
                for n in r["notes"]:
                    if n["muted"] or not (it["pos"] - 1e-6 <= n["start_s"] < it["pos"] + it["len"]):
                        continue
                    notes.append(ma.Note(n["start_qn"], n["end_qn"], n["pitch"], n["velocity"], n["channel"], n["index"],
                                         tr["name"], tr["guid"], it["guid"], it["take_guid"], r["ticks_per_qn"],
                                         n["start_s"], n["end_s"], n["bpm"]))
        if notes:
            midi_tracks[tr["guid"]] = notes
    allmidi = [n for v in midi_tracks.values() for n in v]
    k = (ma.detect_key(allmidi) if key == "auto" else ma.key_from_name(key)) if allmidi else ma.Key()
    mflags: list[ma.MidiFlag] = []
    for g, notes in midi_tracks.items():
        mflags += ma.note_flags(notes, k, info["tempo_bpm"], grid, timing_ms)
    by_name = {}
    for g, notes in midi_tracks.items():
        by_name[notes[0].track + " " + g[:9]] = notes
    for f in ma.clashes(by_name, info["tempo_bpm"]):
        f.detail["clashing_track"] = f.detail["clashing_track"].rsplit(" ", 1)[0]
        mflags.append(f)
    for f in mflags:
        d = ma.flag_to_json(f, "", info["tempo_bpm"])
        d["_conf_ok"] = f.confidence >= min_conf
        flags.append(d)
    report["key"] = {"name": k.name, "confidence": round(k.confidence, 3)}
    report["timing_s"]["midi"] = round(time.time() - t_start, 2)
    log(f"MIDI: {len(midi_tracks)} track(s) checked, key {k.name}")

    # ---------------- audio tracks: render stems -> analyse -> delete
    audio = [tr for tr in tracks if not tr["muted"] and any(not it.get("is_midi") and not it["muted"] for it in tr["items"])]
    stem_dir = Path(tempfile.mkdtemp(prefix="tk_stems_"))
    report["stem_dir"] = str(stem_dir)
    try:
        if audio:
            from .audio_flags import analyse_stem
            t0 = time.time()
            log(f"rendering {len(audio)} audio stem(s) to a temp folder")
            r = b.call("render_stems", track_guids=[t["guid"] for t in audio], dir=str(stem_dir).replace("\\", "/"),
                       timeout=600)
            report["timing_s"]["render_stems"] = round(time.time() - t0, 2)
            report["stem_listing"] = r.get("listing")
            files = {f["guid"]: f for f in r["files"]}
            for tr in audio:
                f = files.get(tr["guid"])
                if not f or not f["exists"]:
                    report["tracks"][tr["name"]] = {"error": "stem not rendered"}
                    continue
                t1 = time.time()
                log(f"analysing {tr['name']}")
                res = analyse_stem(Path(f["file"]), pitch_cents, min_conf)
                rep = {k2: v for k2, v in res.items() if k2 not in ("pitch", "onsets")}
                rep["seconds"] = round(time.time() - t1, 1)
                report["tracks"][tr["name"]] = rep
                if res["silent"]:
                    continue
                src = "audio_poly" if res["poly"] else "audio_mono"
                for pf in res["pitch"]:
                    it = _item_at(tr, pf.t0)
                    fix = ({"kind": "none"} if res["poly"]
                           else {"kind": "pitch_envelope", "amount": round(-pf.value / 100, 4), "unit": "semitones"})
                    flags.append(_audio_flag(tr, it, "pitch", pf.t0, pf.t1, pf.value, "cents", pf.confidence, src,
                                             pf.detail, fix))
                # timing: onsets -> project QN via REAPER's tempo map (exact for any tempo map)
                ons = res["onsets"]
                if ons:
                    q = b.call("times_to_qn", times=[o["t"] for o in ons])
                    for o, qn, bpm in zip(ons, q["qn"], q["bpm"]):
                        g = round(qn * grid) / grid
                        dev = (qn - g) * 60000.0 / bpm
                        if abs(dev) <= timing_ms:
                            continue
                        grid_t = o["t"] - dev / 1000.0
                        it = _item_at(tr, o["t"])
                        flags.append(_audio_flag(tr, it, "timing", min(o["t"], grid_t), max(o["t"], grid_t), dev, "ms",
                                                 o["confidence"], src, {"grid_qn": g, "bpm": round(bpm, 3),
                                                                        "onset_s": round(o["t"], 6),
                                                                        "from_pitch_change": o["from_pitch"]},
                                                 {"kind": "stretch_marker", "amount": round(-dev / 1000, 5), "unit": "s"}))
    finally:
        shutil.rmtree(stem_dir, ignore_errors=True)
    report["stems_deleted"] = not stem_dir.exists()

    # ---------------- full mix for MASTER
    mix_stats = None
    if mix:
        mix_dir = Path(tempfile.mkdtemp(prefix="tk_mix_"))
        try:
            t0 = time.time()
            log("rendering and analysing the full mix for TK Master")
            r = b.call("render_mix", dir=str(mix_dir).replace("\\", "/"), timeout=600)
            if r["exists"]:
                from .analysis import analyze_file
                mix_stats = analyze_file(r["file"], source={"kind": "render", "path": info["path"]})
            report["timing_s"]["mix"] = round(time.time() - t0, 2)
        finally:
            shutil.rmtree(mix_dir, ignore_errors=True)
        report["mix_deleted"] = not mix_dir.exists()

    # ---------------- sidecar
    flags.sort(key=lambda f: (f["time_start_s"], f.get("track_name", "")))
    shown = []
    for i, f in enumerate(flags):
        ok = f.pop("_conf_ok", f["confidence"] >= min_conf)
        if not ok:
            f.setdefault("detail", {})["low_confidence"] = True
        f["id"] = f"g{i + 1:04d}"
        shown.append(f)
    rpp = Path(info["path"]) if info["path"] else None
    doc = {"format": "tk.analysis", "version": 1,
           "generated": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "generator": "glue 0.1.0",
           "project": {"path": info["path"], "tempo_bpm": info["tempo_bpm"], "time_signature": info["time_signature"]},
           "settings": {"pitch_cents": pitch_cents, "timing_ms": timing_ms, "min_confidence": min_conf},
           "flags": shown}
    if k.valid:
        doc["project"]["key"] = k.name
    if rpp and rpp.exists():
        doc["project"]["rpp_sha1"] = hashlib.sha1(rpp.read_bytes()).hexdigest()
    if mix_stats is not None:
        doc["mix_stats"] = mix_stats
    out_path = Path(out) if out else (rpp.with_name(rpp.stem + ".tk-analysis.json") if rpp else Path("unsaved.tk-analysis.json"))
    out_path.write_text(json.dumps(doc, indent=1))
    report["sidecar"] = str(out_path)
    report["flags"] = len(shown)

    # ---------------- markers (one undo point; only "TK ..." markers are touched)
    if markers or markers_dry_run:
        ms = marker_list(shown)
        report["markers"] = b.call("set_markers", markers=ms, dry_run=markers_dry_run,
                                   undo_name=f"TK GLUE: {len(ms)} flag markers")
    report["timing_s"]["total"] = round(time.time() - t_start, 2)
    log(f"{len(shown)} flags -> {out_path}")
    return report


def marker_list(flags: list[dict]) -> list[dict]:
    """One marker per shown flag (regions for notes), named "TK <type> <deviation> <track>", coloured by type."""
    ms = []
    for f in flags:
        if f.get("detail", {}).get("low_confidence"):
            continue
        v, u = f["deviation"]["value"], f["deviation"]["unit"]
        val = {"cents": f"{v:+.0f}c", "ms": f"{v:+.0f}ms", "semitones": f"{v:+.0f}st"}[u]
        if f["type"] == "clash":
            val = f"vs {f['detail'].get('clashing_track', '?')}"
        m = {"pos": f["time_start_s"], "name": f"TK {f['type']} {val} {f.get('track_name', '')}".strip(),
             "color": list(COLORS[f["type"]])}
        if f["type"] in ("pitch", "clash", "out_of_key"):
            m["end"] = max(f["time_end_s"], f["time_start_s"] + 0.05)
        ms.append(m)
    return ms


def _audio_flag(tr, it, typ, t0, t1, value, unit, conf, src, detail, fix) -> dict:
    d = {"id": "", "track_guid": tr["guid"], "track_name": tr["name"], "time_start_s": round(max(0.0, t0), 6),
         "time_end_s": round(max(0.0, t1), 6), "type": typ, "source": src,
         "deviation": {"value": round(value, 2), "unit": unit}, "confidence": round(conf, 3),
         "detail": detail, "suggested_fix": fix, "status": "open"}
    if it:
        d["item_guid"] = it["guid"]
        if it.get("take_guid"):
            d["take_guid"] = it["take_guid"]
    return d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tk_glue.project")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("analyze")
    a1.add_argument("--no-markers", action="store_true")
    a1.add_argument("--markers-dry-run", action="store_true")
    a1.add_argument("--no-mix", action="store_true")
    a1.add_argument("--pitch", type=float, default=20)
    a1.add_argument("--timing", type=float, default=15)
    a1.add_argument("--min-conf", type=float, default=0.5)
    a1.add_argument("--grid", type=float, default=4)
    a1.add_argument("--key", default="auto")
    a1.add_argument("--out")
    a1.add_argument("--report")
    sub.add_parser("tracks")
    a = ap.parse_args(argv)
    b = Bridge()
    b.wait_ready(10)
    if a.cmd == "tracks":
        print(json.dumps({"project": b.call("project_info"), "tracks": b.call("list_tracks"), "tempo": b.call("tempo_map")}, indent=1))
        return 0
    rep = analyze(b, a.pitch, a.timing, a.min_conf, a.grid, a.key, markers=not a.no_markers and not a.markers_dry_run,
                  markers_dry_run=a.markers_dry_run, mix=not a.no_mix, out=a.out)
    if a.report:
        Path(a.report).write_text(json.dumps(rep, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
