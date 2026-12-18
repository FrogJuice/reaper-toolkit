"""GLUE watcher (Step 9): answers requests that plugins leave next to the project, through the REAPER bridge.

  python -m tk_glue.watch [--once] [--interval 1.0]

A plugin can't run Python or talk to REAPER over a network, so TK Master writes <project>.tk-request.json
({"format": "tk.request", "request": "mix_analysis", "id": ...}). This process (with tk_bridge.lua running in
REAPER) renders the full mix to a temp folder, analyses it with the Step 1 core, deletes the render, and writes the
result into <project>.tk-analysis.json as "mix_stats" plus "mix_request_id" (existing flags are kept).
TK Master sees its id and uses the stats as its learned input.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from .bridge import Bridge, BridgeError


def mix_analysis(b: Bridge, request_id: str, log=print) -> Path:
    info = b.call("project_info")
    rpp = Path(info["path"])
    side = rpp.with_name(rpp.stem + ".tk-analysis.json")
    tmp = Path(tempfile.mkdtemp(prefix="tk_mix_"))
    try:
        r = b.call("render_mix", dir=str(tmp).replace("\\", "/"), timeout=900)
        if not r["exists"]:
            raise RuntimeError("REAPER did not render the mix")
        from .analysis import analyze_file
        stats = analyze_file(r["file"], source={"kind": "render", "path": info["path"]})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    doc = None
    if side.exists():
        try:
            doc = json.loads(side.read_text())
        except json.JSONDecodeError:
            doc = None
    if not doc or doc.get("format") != "tk.analysis":
        doc = {"format": "tk.analysis", "version": 1, "generator": "glue 0.1.0",
               "project": {"path": info["path"], "tempo_bpm": info["tempo_bpm"]}, "flags": []}
    doc["generated"] = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc["mix_stats"] = stats
    doc["mix_request_id"] = request_id
    tmp_side = side.with_suffix(".json.tmp")
    tmp_side.write_text(json.dumps(doc, indent=1))
    tmp_side.replace(side)
    log(f"mix analysis for request {request_id}: {stats['loudness']['integrated_lufs']:.1f} LUFS -> {side}")
    return side


def serve_once(b: Bridge, log=print) -> str | None:
    info = b.call("project_info")
    if not info["path"]:
        return None
    rpp = Path(info["path"])
    req = rpp.with_name(rpp.stem + ".tk-request.json")
    if not req.exists():
        return None
    try:
        doc = json.loads(req.read_text())
    except (json.JSONDecodeError, OSError):
        return None   # being written; next pass
    if doc.get("format") != "tk.request" or doc.get("request") != "mix_analysis":
        log(f"ignoring unknown request {req}")
        return None
    rid = str(doc.get("id", ""))
    mix_analysis(b, rid, log)
    req.unlink(missing_ok=True)
    return rid


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tk_glue.watch")
    ap.add_argument("--once", action="store_true", help="answer pending requests once, then exit")
    ap.add_argument("--interval", type=float, default=1.0)
    a = ap.parse_args(argv)
    b = Bridge(timeout=900)
    b.wait_ready(30)
    print("GLUE watcher running (Ctrl+C to stop)" if not a.once else "GLUE watcher: one pass")
    while True:
        try:
            serve_once(b)
        except BridgeError as e:
            print(f"bridge: {e}")
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
