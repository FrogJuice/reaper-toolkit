"""Step 10 driver: the GLUE MCP server, spoken to over stdio exactly like an MCP client (Claude) would, against the
Step 7 test project in a running hidden REAPER (bridge). A direct Bridge is used only to check what changed.
Usage: step10_drive.py <build/step10>. Exit 0 = all checks pass. Writes <build/step10>/step10_report.json."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "glue"))
from tk_glue.bridge import Bridge  # noqa: E402

PY = sys.executable


class Client:
    """Minimal MCP stdio client. Every stdout line must be a JSON-RPC message (checked)."""

    def __init__(self, env: dict | None = None):
        e = dict(os.environ)
        e.update(env or {})
        self.p = subprocess.Popen([PY, "-m", "tk_glue.mcp_server"], cwd=str(ROOT / "glue"), env=e,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.n = 0
        self.bad_lines: list[bytes] = []
        self.progress: list[dict] = []
        self.stderr: list[str] = []
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        for line in self.p.stderr:
            self.stderr.append(line.decode("utf-8", "replace").rstrip())

    def _send(self, msg):
        self.p.stdin.write((json.dumps(msg) + "\n").encode())
        self.p.stdin.flush()

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def request(self, method, params=None):
        self.n += 1
        mid = self.n
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, **({"params": params} if params else {})})
        while True:
            raw = self.p.stdout.readline()
            if not raw:
                raise RuntimeError("server exited: " + "\n".join(self.stderr[-20:]))
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                self.bad_lines.append(raw)
                continue
            if msg.get("method") == "notifications/progress":
                self.progress.append(msg["params"])
                continue
            if msg.get("id") == mid:
                return msg

    def tool(self, name, args=None, progress=None):
        params = {"name": name, "arguments": args or {}}
        if progress is not None:
            params["_meta"] = {"progressToken": progress}
        r = self.request("tools/call", params)["result"]
        data = None
        if not r.get("isError"):
            data = json.loads(r["content"][0]["text"])
        return r, data

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(10)
        except Exception:
            self.p.kill()


def main() -> int:
    b = Bridge(timeout=900)
    try:
        return run(b)
    finally:
        try:
            b.call("quit", timeout=10)
        except Exception:
            pass


def run(b: Bridge) -> int:
    s10 = Path(sys.argv[1])
    checks, report = [], {}

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), str(detail)))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)

    # ---- no REAPER bridge: clear answers, no crash
    empty = Path(tempfile.mkdtemp(prefix="tk_nobridge_"))
    c0 = Client({"TK_BRIDGE_DIR": str(empty)})
    init = c0.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "step10", "version": "0"}})["result"]
    c0.notify("notifications/initialized")
    check("initialize: protocol version negotiated, tools capability", init["protocolVersion"] == "2025-06-18"
          and "tools" in init["capabilities"], init["serverInfo"])
    old = c0.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "x", "version": "0"}})["result"]
    check("older client protocol (2024-11-05) is accepted", old["protocolVersion"] == "2024-11-05")
    tools = c0.request("tools/list")["result"]["tools"]
    names = sorted(t["name"] for t in tools)
    report["tools"] = names
    check("tools/list: the 6 GLUE tools with input schemas",
          names == sorted(["project_status", "analyze_project", "worst_flags", "dry_run_fixes", "apply_fixes", "build_profile"])
          and all(t["inputSchema"]["type"] == "object" for t in tools), names)
    r, d = c0.tool("project_status")
    check("project_status without REAPER: bridge_running false (not an error)", not r["isError"] and d["bridge_running"] is False)
    r, _ = c0.tool("analyze_project")
    check("analyze_project without REAPER: tool error that says how to start the bridge",
          r["isError"] and "tk_bridge.lua" in r["content"][0]["text"], r["content"][0]["text"][:90])
    unk = c0.request("tools/call", {"name": "nope", "arguments": {}})
    check("unknown tool -> JSON-RPC error", "error" in unk)
    nf = c0.request("no/such/method")
    check("unknown method -> -32601", nf.get("error", {}).get("code") == -32601)
    c0.close()

    # ---- with REAPER
    b.wait_ready(300)      # a first start after new plug-ins were installed can spend minutes scanning VSTs
    c = Client()
    c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "step10", "version": "0"}})
    c.notify("notifications/initialized")

    r, st = c.tool("project_status")
    track_names = [t["name"] for t in st["tracks"]]
    report["status"] = st
    check("project_status: bridge running, project and tracks listed", st["bridge_running"] and len(track_names) >= 6, track_names)

    undo0 = b.call("can_undo")["undo"]
    chunks0 = b.call("item_chunks")
    # "analyze this project"
    r, an = c.tool("analyze_project", {"key": "auto"}, progress="p1")
    report["analyze"] = an
    check("analyze_project: analysis written, flags on several tracks", not r["isError"] and an["flag_total"] > 20
          and len(an["flags_by_track"]) >= 4, f"{an and an['flag_total']} flags, {an and list(an['flags_by_track'])}")
    check("analyze_project: full-mix stats for TK Master, temp audio deleted", an["mix_stats"] and an["temp_audio_deleted"])
    check("analyze_project: progress notifications streamed", len(c.progress) >= 2, f"{len(c.progress)} updates")
    check("analyze_project with markers=none changes nothing in the project",
          b.call("can_undo")["undo"] == undo0 and b.call("item_chunks") == chunks0)
    r, an2 = c.tool("analyze_project", {"markers": "dry_run", "mix": False})
    check("markers=dry_run lists the markers and adds none", not r["isError"] and len(an2["markers_would_add"]) > 0
          and b.call("can_undo")["undo"] == undo0, f"{len(an2.get('markers_would_add', []))} listed")

    # "show me the worst flags"
    r, wf = c.tool("worst_flags", {"limit": 8})
    sev = [f["severity"] for f in wf["flags"]]
    report["worst"] = wf
    check("worst_flags: ranked by severity, limited", not r["isError"] and len(sev) == 8 and sev == sorted(sev, reverse=True), sev)
    r, wl = c.tool("worst_flags", {"track": "lead", "type": "pitch"})
    check("worst_flags track filter: 'lead' resolves to the exact track, not 'Synth Lead'",
          not r["isError"] and wl["flags"] and all(f["track"] == "Lead" and f["type"] == "pitch" for f in wl["flags"]),
          f"{len(wl['flags'] if wl else [])} flags")
    r, _ = c.tool("worst_flags", {"track": "kazoo"})
    check("worst_flags unknown track -> error listing the tracks", r["isError"] and "Tracks:" in r["content"][0]["text"])

    # "dry-run fixes on the vocal" (the monophonic 'Lead' track stands in for a vocal)
    r, dr = c.tool("dry_run_fixes", {"track": "Lead", "strength": 0.7})
    report["dry_run"] = dr
    check("dry_run_fixes on one track: every change is on that track, all validated",
          not r["isError"] and dr["ok"] and dr["changes"] and all(x["track"] == "Lead" for x in dr["changes"])
          and all(x["status"] in ("would_apply", "rejected") for x in dr["changes"]),
          f"{len(dr['changes'] if dr else [])} changes, kinds {sorted({x['kind'] for x in dr['changes']}) if dr else ''}")
    check("dry run changes nothing (items, master, undo history)",
          b.call("item_chunks") == chunks0 and b.call("can_undo")["undo"] == undo0)

    r, _ = c.tool("apply_fixes", {"plan_hash": "0" * 40})
    check("apply_fixes refuses a wrong plan_hash", r["isError"] and b.call("can_undo")["undo"] == undo0)
    r, ap = c.tool("apply_fixes", {"plan_hash": dr["plan_hash"]})
    report["apply"] = ap
    n_acc = sum(1 for x in dr["changes"] if x["status"] == "would_apply")
    undo1 = b.call("can_undo")["undo"]
    check("apply_fixes: applied the dry-run changes as ONE undo point", not r["isError"] and ap["applied"] == n_acc
          and undo1 == f"TK GLUE: fix {n_acc} flags", f"{ap}, undo={undo1!r}")
    chunks1 = b.call("item_chunks")
    lead_items = {it["guid"] for t in b.call("list_tracks") if t["name"] == "Lead" for it in t["items"]}
    changed = {g for g in chunks0["items"] if chunks0["items"][g] != chunks1["items"].get(g)}
    check("only the Lead track's flagged items changed; master untouched",
          changed and changed <= lead_items and chunks0["master"] == chunks1["master"], f"{len(changed)} items changed")
    r, wl2 = c.tool("worst_flags", {"track": "Lead"})
    fixed_ids = {x["id"] for x in dr["changes"] if x["status"] == "would_apply"}
    check("fixed flags are no longer listed as open", not (fixed_ids & {f["id"] for f in wl2["flags"]}))
    r, _ = c.tool("apply_fixes", {"plan_hash": dr["plan_hash"]})
    check("an applied plan can't be applied again (needs a new dry run)", r["isError"] and b.call("can_undo")["undo"] == undo1)
    while (b.call("can_undo")["undo"] or "").startswith("TK GLUE"):
        b.call("undo")
    check("one REAPER undo per run restores every item and the master", b.call("item_chunks") == chunks0)

    # "build a profile from these files" (temp profiles folder; the user's real profiles are not touched)
    tmp = Path(tempfile.mkdtemp(prefix="tk_mcp_prof_"))
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps({"profiles_dir": str(tmp / "profiles"), "library_dir": str(tmp / "library")}))
    cp = Client({"TK_CONFIG": str(cfg)})
    cp.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "step10", "version": "0"}})
    files = [str(s10 / "fixtures" / f) for f in ("drums.wav", "bass.wav", "pad.wav")]
    r, p0 = cp.tool("build_profile", {"name": "MCP test refs", "files": files, "dry_run": True})
    check("build_profile dry_run: summary, nothing written", not r["isError"] and p0["written"] is False
          and not any((tmp / "profiles").glob("*.profile.json")), p0 and {k: p0[k] for k in ("name", "kind", "tracks")})
    r, p1 = cp.tool("build_profile", {"name": "MCP test refs", "files": files})
    ok = not r["isError"] and Path(p1["written"]).exists()
    prof = json.loads(Path(p1["written"]).read_text()) if ok else {}
    report["profile"] = p1
    check("build_profile writes a valid set profile", ok and prof.get("kind") == "set" and prof.get("track_count") == 3,
          p1 and p1.get("written"))
    try:
        import jsonschema
        jsonschema.validate(prof, json.loads((ROOT / "shared" / "spec" / "profile.v1.schema.json").read_text()))
        check("profile validates against profile.v1.schema.json", True)
    except Exception as e:
        check("profile validates against profile.v1.schema.json", False, e)
    r, _ = cp.tool("build_profile", {"name": "MCP test refs", "files": files})
    check("build_profile won't overwrite an existing profile without overwrite=true", r["isError"])
    r, _ = cp.tool("build_profile", {"name": "x", "files": [str(s10 / "fixtures" / "drums.truth.json")]})
    check("build_profile rejects non-audio files", r["isError"])
    cp.close()

    check("stdout carried only JSON-RPC messages (GLUE's prints went to stderr)", not (c.bad_lines or c0.bad_lines or cp.bad_lines),
          f"{len(c.bad_lines)} bad lines")
    c.close()

    report["checks"] = [{"name": n, "pass": p, "detail": d} for n, p, d in checks]
    (s10 / "step10_report.json").write_text(json.dumps(report, indent=1, default=str))
    failed = [n for n, p, _ in checks if not p]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
