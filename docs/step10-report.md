# Step 10 report: MCP server over GLUE (2026-11-22)

## What exists
`glue/tk_glue/mcp_server.py` lets Claude (or any MCP client) call GLUE.

- **Same code as the CLIs.** It calls the Step 7/8 functions, so every rule still holds:
  - non-destructive edits, flagged items only, one undo step;
  - dry run before apply;
  - temp renders deleted.
- **Transport: stdio only.** The client starts the process and talks over stdin/stdout. There is no network
  listener.
- **No new packages.** It is a small, dependency-free JSON-RPC implementation (MCP 2025-06-18, also accepts
  2025-03-26 and 2024-11-05). The official `mcp` SDK would have added about 10 packages, including HTTP servers this
  toolkit doesn't want.
- **Clean protocol stream.** Anything GLUE prints goes to stderr, so stdout carries only protocol messages.
- **Progress.** Long tools send progress notifications (stage by stage) when the client asks for them.

| Tool | You'd say | What it does | Changes the project? |
|---|---|---|---|
| `project_status` | "is REAPER connected?" | Bridge running? Project, tracks, tempo, current analysis counts | No |
| `analyze_project` | "analyze this project" | Step 7 analysis, writes the sidecar plus mix stats. `markers`: `none` (default), `dry_run` (list them), `place` (one undo point) | Only with `markers=place` |
| `worst_flags` | "show me the worst flags" | Open flags ranked by severity = \|deviation\| / threshold × confidence (out-of-key and clash count as 3). Filter by track or type. | No |
| `dry_run_fixes` | "dry-run fixes on the vocal" | Step 8 plan, optionally one track, then REAPER validates and lists every change. Saves the plan and returns a `plan_hash`. | No |
| `apply_fixes` | "apply them" | Only with the `plan_hash` from the passing dry run. One undo point "TK GLUE: fix N flags". A plan can be applied once. | Yes, one undo step |
| `build_profile` | "build a profile from these files" | One-off TK Master reference from local audio files. `dry_run` summarises without writing. Never overwrites unless `overwrite=true`. | No (writes a profile file) |

**Track names:** an exact match (case-insensitive) wins, then a unique substring. "lead" means `Lead`, not
`Synth Lead`. If nothing matches, the error lists the tracks so Claude can ask. There's no "vocal" synonym: say
the track's name, or Claude picks it from the list.

The server's instructions tell Claude to show the dry-run changes and only call `apply_fixes` after you agree.
The `plan_hash` requirement enforces the dry-run-first part in code.

## Turning it on
- **Claude Code:** `A:\reaper-toolkit\.mcp.json` registers it as `reaper-glue` for sessions opened in
  `A:\reaper-toolkit`. Claude Code asks you to approve a project MCP server the first time.
- **Claude Desktop:** I didn't touch its config. To add it, put the same `reaper-glue` entry from `.mcp.json`
  under `mcpServers` in `%APPDATA%\Claude\claude_desktop_config.json`.
- **Project tools need the bridge running** (REAPER: run `glue/bridge/tk_bridge.lua`). `build_profile` and
  `worst_flags` with a `sidecar` path work without REAPER.

## Test: `scripts/test-step10.ps1`: 30/30 pass
The driver (`glue/tests/step10_drive.py`) starts the server as a subprocess and speaks MCP over stdio exactly as
a client does. It uses the Step 7 test project in a hidden REAPER. A separate direct bridge connection checks what
actually changed.

| Check | Result |
|---|---|
| initialize, tools/list | protocol negotiated (2025-06-18 and 2024-11-05), 6 tools with schemas |
| No REAPER | `project_status` says bridge not running; `analyze_project` returns a tool error saying how to start the bridge; unknown tool/method give JSON-RPC errors |
| analyze_project | 86 flags on 7 tracks, mix stats written, temp audio deleted, 8 progress updates, undo history and every item unchanged |
| markers=dry_run | 86 markers listed, none added |
| worst_flags | ranked (3.15, 3.05, 3.0 …), limited to 8; "lead" + pitch → only `Lead`; unknown track → error listing tracks |
| dry_run_fixes on Lead | 14 changes (stretch markers and pitch envelope), all on Lead, all validated; items, master and undo history unchanged |
| apply_fixes | wrong hash refused; right hash applied 14 as one undo point "TK GLUE: fix 14 flags"; only the Lead item changed, master untouched; fixed flags no longer open; second apply of the same plan refused |
| Undo | one REAPER undo restored every item and the master |
| build_profile (temp profiles folder) | dry run wrote nothing; then a valid 3-file set profile (passes profile.v1 schema); overwrite refused; non-audio file refused |
| Protocol hygiene | 0 non-JSON lines on stdout across all three server runs |

**Regression after the changes below:** unit tests 179/179; `test-step7.ps1`, `test-step8.ps1`,
`test-step9.ps1` and `test-step10.ps1` all pass.

## Other changes
- **The bridge folder moved out of AppData.** It is now `%USERPROFILE%\.reaper-toolkit\bridge` in both
  `tk_bridge.lua` and `bridge.py`; `TK_BRIDGE_DIR` still overrides it.
  - **Why:** the Claude desktop app sees a private copy of `%APPDATA%`. I confirmed this from a process started
    outside the app: the real `%APPDATA%\ReaperToolkit` held only config.json, while the app saw `bridge\` and
    `flag-exports\` there too.
  - **Effect before the fix:** an MCP server launched by the app would have written requests REAPER never sees.
  - **Verified:** a file written to the new folder from inside the app is visible outside it.
  - **Test:** `tests/test_bridge_dir.py` checks the Python and Lua defaults stay identical and outside AppData.
  - **What you do:** nothing, as long as REAPER runs the updated `tk_bridge.lua`.
- `project.analyze` now logs each stage: MIDI, stem render, each track, mix. That drives the progress updates,
  and the CLI prints them too.

## Not verified
- **Not exercised from a real Claude client.** The test client follows the MCP spec, but Claude Code and Claude
  Desktop themselves weren't run against it. The first real check is approving `reaper-glue` in a Claude Code
  session in `A:\reaper-toolkit` and asking "analyze this project".
- **Client timeouts on long analyses.** A big project can take minutes. If a client's MCP tool timeout is shorter,
  the call fails on the client side while GLUE finishes. Claude Code's limit can be raised with the
  `MCP_TOOL_TIMEOUT` environment variable. I haven't checked whether progress updates extend it.
- **Tested on the synthetic test project only,** not on one of your real sessions.
