"""GLUE MCP server (Step 10): lets Claude (or any MCP client) call GLUE.

  python -m tk_glue.mcp_server          # MCP over stdio (JSON-RPC 2.0, one message per line)

Transport is stdio only: the client starts this process and talks to it through its stdin and stdout. There is
no network listener. Dependency-free on purpose. The official `mcp` SDK also ships HTTP transports, which this
toolkit has no use for, and 5 tools don't need it.

Tools (all go through the same GLUE code as the CLIs, so every Step 7/8 rule still holds):
  project_status     read-only: is the REAPER bridge running, which project, tracks, is there an analysis
  analyze_project    Step 7 analysis -> <project>.tk-analysis.json. Markers default to NONE here (no project edit);
                     markers="dry_run" lists them, markers="place" adds them as one undo point
  worst_flags        read-only: the open flags ranked by severity (deviation / threshold x confidence)
  dry_run_fixes      Step 8 plan + dry run, optionally for one track ("the vocal"): REAPER validates every change
                     and lists it; nothing in the project changes. Returns a plan_hash
  apply_fixes        applies the plan that passed the dry run, only if you pass that plan_hash back: one undo
                     point "TK GLUE: fix N flags", only flagged items, non-destructive
  build_profile      one-off reference profile from local audio files (analysed now, cached; never streamed audio)

Long tools report progress (notifications/progress) when the client sends a progressToken.
Anything GLUE prints goes to stderr; stdout carries only protocol messages.
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

from . import fix as fx
from .bridge import Bridge, BridgeError

SERVER_INFO = {"name": "reaper-toolkit-glue", "version": "0.1.0"}
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
AUDIO_EXT = {".wav", ".flac", ".aif", ".aiff", ".mp3", ".ogg", ".m4a"}
INSTRUCTIONS = (
    "GLUE for the user's REAPER toolkit. REAPER must be running with glue/bridge/tk_bridge.lua loaded for the "
    "project tools (project_status says if it is). Typical flow: analyze_project -> worst_flags -> dry_run_fixes "
    "(show the user the listed changes) -> apply_fixes only after the user says yes. Fixes are non-destructive, touch "
    "only flagged items and are one REAPER undo step.")

_STR = {"type": "string"}
TOOLS = [
    {"name": "project_status",
     "description": "Read-only. Whether REAPER's GLUE bridge is running, the open project, its tracks (name, item "
                    "count, MIDI or audio), tempo, and whether an analysis exists (flag counts).",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "analyze_project",
     "description": "Analyse the open REAPER project (pitch + timing on audio tracks, timing/out-of-key/clash on MIDI, "
                    "full-mix stats for TK Master). Renders stems to a temp folder that is deleted afterwards. Writes "
                    "<project>.tk-analysis.json. Can take minutes. markers: none (default, no project change), "
                    "dry_run (list the markers), place (add 'TK ...' markers as one undo point).",
     "inputSchema": {"type": "object", "properties": {
         "markers": {"type": "string", "enum": ["none", "dry_run", "place"], "default": "none"},
         "pitch_cents": {"type": "number", "default": 20, "description": "pitch flag threshold"},
         "timing_ms": {"type": "number", "default": 15, "description": "timing flag threshold"},
         "min_confidence": {"type": "number", "default": 0.5},
         "grid": {"type": "number", "default": 4, "description": "grid divisions per beat (4 = 16ths in 4/4)"},
         "key": {"type": "string", "default": "auto", "description": "'auto' or e.g. 'E minor'"},
         "mix": {"type": "boolean", "default": True, "description": "also analyse the full mix for TK Master"}}},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "worst_flags",
     "description": "Read-only. The worst open flags from the latest analysis, ranked by severity = |deviation| / "
                    "threshold x confidence (out-of-key and clash count as 3). Filter by track or type.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "default": 10},
         "track": {"type": "string", "description": "track name (exact, else substring; case-insensitive)"},
         "type": {"type": "string", "enum": ["pitch", "timing", "out_of_key", "clash"]},
         "include_low_confidence": {"type": "boolean", "default": False},
         "sidecar": {"type": "string", "description": "path to a .tk-analysis.json (default: the open project's)"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "dry_run_fixes",
     "description": "Plan fixes for the flagged notes and have REAPER validate and list every change WITHOUT changing "
                    "anything. Optionally only one track. Saves the plan as <project>.tk-fixplan.json and returns a "
                    "plan_hash. Show the user the changes before calling apply_fixes.",
     "inputSchema": {"type": "object", "properties": {
         "strength": {"type": "number", "default": 0.7, "description": "0-1, how far toward the target to move"},
         "track": {"type": "string", "description": "only this track (exact, else substring; case-insensitive)"},
         "types": {"type": "array", "items": {"type": "string", "enum": ["timing", "pitch", "midi"]}},
         "reject": {"type": "array", "items": _STR, "description": "flag ids to leave unfixed"},
         "min_confidence": {"type": "number", "default": 0.5}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "apply_fixes",
     "description": "Apply the plan that passed dry_run_fixes. Requires that dry run's plan_hash (refuses if the plan "
                    "changed or no dry run passed). One undo point 'TK GLUE: fix N flags'; only flagged items; "
                    "stretch markers / take pitch / MIDI note edits, never the audio itself. Ask the user first.",
     "inputSchema": {"type": "object", "properties": {"plan_hash": _STR}, "required": ["plan_hash"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "build_profile",
     "description": "Build a one-off reference profile (tonal balance, loudness, dynamics, width) for TK Master from "
                    "local audio files. Files are analysed now (cached by file identity); no audio is copied. "
                    "Refuses to overwrite an existing profile unless overwrite=true.",
     "inputSchema": {"type": "object", "properties": {
         "name": _STR,
         "files": {"type": "array", "items": _STR, "minItems": 1},
         "overwrite": {"type": "boolean", "default": False},
         "dry_run": {"type": "boolean", "default": False, "description": "analyse and summarise, write nothing"}},
         "required": ["name", "files"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
]


class ToolError(Exception):
    pass


# ----------------------------------------------------------------------------- helpers

def _bridge(timeout: float = 900.0) -> Bridge:
    b = Bridge(timeout=timeout)
    try:
        b.wait_ready(3)
    except BridgeError:
        raise ToolError(f"REAPER's GLUE bridge is not running (no {b.dir / 'bridge.ready'}). In REAPER: Actions > "
                        "Show action list > Load ReaScript... > glue/bridge/tk_bridge.lua, then run it.")
    return b


def _side_path(b: Bridge) -> Path:
    return fx._paths(b)[0]


def _match_track(names: list[str], want: str) -> str:
    w = want.strip().lower()
    exact = [n for n in names if n.lower() == w]
    if exact:
        return exact[0]
    sub = [n for n in names if w in n.lower()]
    if len(sub) == 1:
        return sub[0]
    if not sub:
        raise ToolError(f"no track matches {want!r}. Tracks: {', '.join(names)}")
    raise ToolError(f"{want!r} matches several tracks ({', '.join(sub)}); use the exact name")


def _severity(f: dict, settings: dict) -> float:
    v = abs(f["deviation"]["value"])
    base = {"pitch": settings.get("pitch_cents") or 20.0, "timing": settings.get("timing_ms") or 15.0}.get(f["type"])
    s = v / base if base else 3.0
    return round(s * float(f.get("confidence", 1.0)), 3)


def _brief(f: dict, settings: dict) -> dict:
    d = f["deviation"]
    out = {"id": f["id"], "track": f.get("track_name"), "type": f["type"], "source": f.get("source"),
           "time_s": [f["time_start_s"], f["time_end_s"]], "deviation": f"{d['value']:+g} {d['unit']}",
           "confidence": f.get("confidence"), "severity": _severity(f, settings), "status": f.get("status")}
    det = f.get("detail") or {}
    for k in ("note", "key", "nearest", "clashing_track", "low_confidence", "polyphonic"):
        if k in det:
            out[k] = det[k]
    if f.get("suggested_fix"):
        out["suggested_fix"] = f["suggested_fix"].get("kind")
    return out


# ----------------------------------------------------------------------------- tools

def t_project_status(args, log):
    b = Bridge(timeout=30)
    if not b.ready():
        return {"bridge_running": False, "bridge_dir": str(b.dir),
                "hint": "load and run glue/bridge/tk_bridge.lua in REAPER"}
    info = b.call("project_info")
    tracks = b.call("list_tracks")
    out = {"bridge_running": True, "project": info, "tempo": b.call("tempo_map"),
           "tracks": [{"name": t["name"], "items": len(t["items"]),
                       "midi": any(i.get("is_midi") for i in t["items"])} for t in tracks]}
    side = _side_path(b)
    if side.exists():
        doc = json.loads(side.read_text(encoding="utf-8"))
        counts: dict[str, dict[str, int]] = {}
        for f in doc.get("flags", []):
            c = counts.setdefault(f.get("status", "open"), {})
            c[f["type"]] = c.get(f["type"], 0) + 1
        out["analysis"] = {"path": str(side), "generated": doc.get("generated"), "flags": counts,
                           "has_mix_stats": "mix_stats" in doc}
    else:
        out["analysis"] = None
    return out


def t_analyze_project(args, log):
    from .project import analyze, marker_list
    b = _bridge()
    mk = args.get("markers", "none")
    rep = analyze(b, float(args.get("pitch_cents", 20)), float(args.get("timing_ms", 15)),
                  float(args.get("min_confidence", 0.5)), float(args.get("grid", 4)), str(args.get("key", "auto")),
                  markers=(mk == "place"), markers_dry_run=(mk == "dry_run"), mix=bool(args.get("mix", True)), log=log)
    side = Path(rep["sidecar"])
    doc = json.loads(side.read_text(encoding="utf-8"))
    flags = doc["flags"]
    by: dict[str, dict[str, int]] = {}
    for f in flags:
        by.setdefault(f.get("track_name") or "?", {}).setdefault(f["type"], 0)
        by[f.get("track_name") or "?"][f["type"]] += 1
    st = doc.get("settings", {})
    worst = sorted((f for f in flags if not f.get("detail", {}).get("low_confidence")),
                   key=lambda f: -_severity(f, st))[:5]
    out = {"sidecar": str(side), "key": rep.get("key"), "flag_total": len(flags), "flags_by_track": by,
           "worst": [_brief(f, st) for f in worst], "mix_stats": "mix_stats" in doc,
           "temp_audio_deleted": bool(rep.get("stems_deleted", True)) and bool(rep.get("mix_deleted", True)),
           "markers": mk, "seconds": rep.get("timing_s")}
    if mk == "dry_run":
        out["markers_would_add"] = marker_list(flags)
    if mk == "place":
        out["markers_note"] = "added as one undo point (REAPER Edit > Undo removes them)"
    return out


def t_worst_flags(args, log):
    if args.get("sidecar"):
        side = Path(args["sidecar"])
    else:
        side = _side_path(_bridge(60))
    if not side.exists():
        raise ToolError(f"no analysis yet ({side}); run analyze_project first")
    doc = json.loads(side.read_text(encoding="utf-8"))
    st = doc.get("settings", {})
    flags = [f for f in doc["flags"] if f.get("status", "open") == "open"]
    if not args.get("include_low_confidence"):
        flags = [f for f in flags if not f.get("detail", {}).get("low_confidence")]
    if args.get("track"):
        tn = _match_track(sorted({f.get("track_name") or "" for f in doc["flags"]}), args["track"])
        flags = [f for f in flags if f.get("track_name") == tn]
    if args.get("type"):
        flags = [f for f in flags if f["type"] == args["type"]]
    flags.sort(key=lambda f: (-_severity(f, st), f["time_start_s"]))
    lim = max(1, int(args.get("limit", 10)))
    return {"sidecar": str(side), "generated": doc.get("generated"), "open_matching": len(flags),
            "thresholds": st, "flags": [_brief(f, st) for f in flags[:lim]]}


def t_dry_run_fixes(args, log):
    b = _bridge()
    side_p, plan_p = fx._paths(b)
    if not side_p.exists():
        raise ToolError(f"no analysis yet ({side_p}); run analyze_project first")
    sidecar = json.loads(side_p.read_text(encoding="utf-8"))
    types = set(args.get("types") or ["timing", "pitch", "midi"])
    plan = fx.make_plan(b, sidecar, float(args.get("strength", 0.7)), types, float(args.get("min_confidence", 0.5)),
                        set(args.get("reject") or []))
    track = None
    if args.get("track"):
        track = _match_track([t["name"] for t in b.call("list_tracks")], args["track"])
        plan["ops"] = [o for o in plan["ops"] if o["track"] == track]
        plan["manual"] = [m for m in plan["manual"] if m.get("track") == track]
        plan["track"] = track
    if not plan["ops"]:
        plan_p.write_text(json.dumps(plan, indent=1))
        return {"track": track, "ops": 0, "manual": plan["manual"], "plan": str(plan_p),
                "note": "nothing can be fixed automatically" + (f" on {track}" if track else "")}
    log(f"dry run of {len(plan['ops'])} ops")
    res = fx.dry_run(b, plan)
    plan_p.write_text(json.dumps(plan, indent=1))
    ops = {o["id"]: o for o in plan["ops"]}
    changes = [{"id": r["id"], "status": r["status"], "track": ops.get(r["id"], {}).get("track"),
                "kind": ops.get(r["id"], {}).get("kind"), "deviation": ops.get(r["id"], {}).get("deviation"),
                "change": r.get("change") or r.get("error")} for r in res["ops"]]
    return {"track": track, "strength": plan["strength"], "plan": str(plan_p), "ok": bool(plan["dry_run_ok"]),
            "plan_hash": plan["dry_run_ok"], "changes": changes,
            "manual": [{"id": m["id"], "track": m.get("track"), "type": m["type"], "reason": m["reason"]}
                       for m in plan["manual"]],
            "project_changed": False,
            "next": ("apply_fixes with this plan_hash (after the user agrees)" if plan["dry_run_ok"]
                     else "the dry run found problems; nothing can be applied")}


def t_apply_fixes(args, log):
    b = _bridge()
    side_p, plan_p = fx._paths(b)
    if not plan_p.exists():
        raise ToolError("no plan; run dry_run_fixes first")
    plan = json.loads(plan_p.read_text(encoding="utf-8"))
    current = fx._ops_hash(plan.get("ops", []))
    if not plan.get("dry_run_ok") or plan["dry_run_ok"] != current:
        raise ToolError("the saved plan has no passing dry run (or it was edited since); run dry_run_fixes again")
    if args.get("plan_hash") != current:
        raise ToolError("plan_hash does not match the plan that passed the dry run; run dry_run_fixes again")
    res = fx.apply(b, plan)
    plan["dry_run_ok"] = None       # a plan is applied once; another run needs a fresh dry run
    plan["applied"] = True
    plan_p.write_text(json.dumps(plan, indent=1))
    side = fx.mark_sidecar(json.loads(side_p.read_text(encoding="utf-8")), plan, res)
    side_p.write_text(json.dumps(side, indent=1))
    n = sum(1 for o in plan["ops"] if o.get("accept", True))
    return {"applied": res["applied"], "skipped": res["skipped"], "undo_point": f"TK GLUE: fix {n} flags",
            "undo": "REAPER Edit > Undo reverts the whole run in one step", "track": plan.get("track")}


def t_build_profile(args, log):
    from .profiles.builder import save_profile
    from .profiles.config import load_paths
    from .profiles.runner import build_oneoff
    name = str(args.get("name", "")).strip()
    if not name:
        raise ToolError("name is required")
    files = [Path(f) for f in args.get("files") or []]
    if not files:
        raise ToolError("files is required (local audio files)")
    bad = [str(f) for f in files if not f.is_file() or f.suffix.lower() not in AUDIO_EXT]
    if bad:
        raise ToolError(f"not local audio files ({', '.join(sorted(AUDIO_EXT))}): {bad}")
    paths = load_paths().ensure()
    log(f"analysing {len(files)} file(s)")
    prof, _ = build_oneoff(paths, name, [str(f) for f in files], write=False)
    import re
    slug = re.sub(r"[^A-Za-z0-9]+", "-", prof["name"]).strip("-").lower() or "profile"
    target = paths.profiles / f"{slug}.profile.json"
    summary = {"name": prof["name"], "kind": prof.get("kind"), "tracks": prof.get("track_count", len(files)),
               "target": str(target)}
    for k in ("loudness", "dynamics", "width", "true_peak_dbtp", "reliability"):
        if k in prof:
            summary[k] = prof[k]
    if args.get("dry_run"):
        summary["written"] = False
        return summary
    if target.exists() and not args.get("overwrite"):
        raise ToolError(f"{target} already exists; pass overwrite=true or pick another name")
    summary["written"] = str(save_profile(prof, paths.profiles))
    return summary


HANDLERS = {"project_status": t_project_status, "analyze_project": t_analyze_project, "worst_flags": t_worst_flags,
            "dry_run_fixes": t_dry_run_fixes, "apply_fixes": t_apply_fixes, "build_profile": t_build_profile}


# ----------------------------------------------------------------------------- protocol

class Server:
    def __init__(self, out):
        self.out = out          # the real stdout (binary); sys.stdout is redirected to stderr
        self.protocol = PROTOCOLS[0]

    def send(self, msg: dict):
        self.out.write((json.dumps(msg, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
        self.out.flush()

    def handle(self, msg: dict):
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if method is None:
            return None         # a response to something we never send
        if mid is None:
            return None         # notifications (initialized, cancelled): nothing to answer
        try:
            if method == "initialize":
                want = params.get("protocolVersion")
                self.protocol = want if want in PROTOCOLS else PROTOCOLS[0]
                result = {"protocolVersion": self.protocol, "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                result = self.call_tool(params)
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        except Exception as e:  # protocol-level failure
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call_tool(self, params: dict) -> dict:
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in HANDLERS:
            raise ValueError(f"unknown tool: {name}")
        token = (params.get("_meta") or {}).get("progressToken")
        n = [0]

        def log(s):
            print(s, file=sys.stderr, flush=True)
            if token is not None:
                n[0] += 1
                self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": token, "progress": n[0], "message": str(s)[:200]}})
        try:
            data = HANDLERS[name](args, log)
            text = json.dumps(data, indent=1, ensure_ascii=False, default=str)
            res = {"content": [{"type": "text", "text": text}], "isError": False}
            if self.protocol >= "2025-06-18":
                res["structuredContent"] = json.loads(text)
            return res
        except (ToolError, BridgeError, ValueError, RuntimeError, FileNotFoundError) as e:
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            return {"content": [{"type": "text", "text": f"unexpected {type(e).__name__}: {e}"}], "isError": True}


def main() -> int:
    out = sys.stdout.buffer
    sys.stdout = sys.stderr      # stray prints from GLUE must never corrupt the protocol stream
    srv = Server(out)
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            srv.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"parse error: {e}"}})
            continue
        batch = msg if isinstance(msg, list) else [msg]
        replies = [r for r in (srv.handle(m) for m in batch if isinstance(m, dict)) if r]
        for r in replies:
            srv.send(r)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(main())
