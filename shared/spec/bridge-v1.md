# Bridge v1: GLUE ↔ REAPER (file-based, no network)

Source:
- `glue/bridge/tk_bridge.lua`, the REAPER side. Run it once per session as an action.
- `glue/bridge/tk_bridge_fix.lua`, which adds the Step 8 fix commands.
- `glue/tk_glue/bridge.py`, the Python side.

## Why a new minimal bridge (Step 7 evaluation, November 2026)
| Option | How it talks to REAPER | Verdict |
|---|---|---|
| python-reapy (and forks reapy-boost, reapy-next) | REAPER's "distant API": you enable reapy's ReaScript and configure Python inside REAPER, then it talks over a local socket | Not adopted. It needs a change to your REAPER configuration and Python running inside REAPER. Maintenance is split across forks, and reapy-next's setup guide is macOS-only. |
| bonfire-systems/reaper-mcp, itsuzef/reaper-mcp, reaper-mcp (PyPI) | MCP servers built on python-reapy | Not adopted, for the same reapy requirement. They also bundle about 60 tools, including destructive ones. |
| xDarkzx/Reaper-MCP, TwelveTake REAPER MCP | A Lua script in REAPER exchanging JSON files (TwelveTake can optionally use HTTP via LuaSocket) | This is the right design, and the one adopted here. Not adopted wholesale because they bring 150+ tools. Our rules are: non-destructive, only flagged items, one undo step, dry run. Those are easier to guarantee in about 15 commands we own than to audit across someone else's 150. |

This choice is based on the projects' own pages. I did not run them.

## Protocol
- **Folder:** `$TK_BRIDGE_DIR`, otherwise `%USERPROFILE%\.reaper-toolkit\bridge`. Not under AppData (changed in
  Step 10): packaged apps such as the Claude desktop app see a private copy of AppData, so GLUE started from them
  (e.g. the MCP server) would write requests REAPER never sees.
- **Request:** GLUE writes `req/<id>.json` atomically (temp file, then rename), containing `{"cmd": "...", "args": {...}}`.
- **Response:** the Lua script polls on REAPER's main thread (defer), runs the command and writes `resp/<id>.json` as
  `{"id", "ok", "result" | "error"}`.
- **Running indicator:** `bridge.ready` exists while the bridge runs.
- **Locked requests:** a request that can't be read yet (for example, a new file briefly locked by antivirus) is retried for up to about 2 s.

## Commands
| Command | Changes the project? |
|---|---|
| ping, project_info, list_tracks, tempo_map, times_to_qn, midi_notes, list_markers, can_undo, render_settings, item_chunks | no |
| render_stems(track_guids, dir), render_mix(dir) | No. Render settings and the track selection are saved first and restored afterwards (the test checks this). Stems use `RENDER_SETTINGS = 3`: the value 2 is silently turned into 0 (master) by REAPER 7.84. |
| set_markers(markers, dry_run) | Only "TK ..." markers and regions. ONE undo point. The dry run lists changes only. |
| apply_fixes(ops, dry_run) | Only the given takes: stretch markers, take pitch or pitch envelope, MIDI notes. Every op is validated first (the note or item must still match). ONE undo point. The dry run lists changes only. |
| fx_param(track_guid, fx_name, param[, value]) | Sets one FX parameter (used to trigger plugin host actions). |
| undo, redo, save_project, quit | Used by GLUE and the tests. |

## Sidecar additions (Step 9, optional and v1-compatible)
`mix_request_id` is the id of the TK Master request (`<project>.tk-request.json`, format `tk.request`) that the
sidecar's `mix_stats` answers. It is written by `python -m tk_glue.watch`.
