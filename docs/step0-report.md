# Step 0 report: setup and feasibility (2026-11-19)

## Environment (already installed, nothing new installed system-wide)
- REAPER 7.84 x64. VS 2022 Build Tools (MSVC 14.44, Windows SDK 10.0.26100, bundled CMake + Ninja).
- Python 3.12.10, git. Not installed: uv (used a stdlib venv at `glue/.venv`) and pluginval
  (needed in Step 3; it would go repo-local, not system-wide).
- Repo-local downloads: JUCE 9.0.5 and justinfrankel/reaper-sdk, both as git submodules.
- Plugins install to `%LOCALAPPDATA%\Programs\Common\VST3`. That folder is per-user (no admin)
  and already on REAPER's scan path.

## Hello-world VST3
`TK Hello (ReaperToolkit)` builds clean and loads in REAPER. Audio passes through untouched.

## REAPER API feasibility: YES (verified by automated test)
Test: `scripts/test-hello-in-reaper.ps1` starts an isolated REAPER instance (`-newinst`,
its own resource folder) and runs a Lua driver. The driver loads the plugin on a track with
an audio item and sets the plugin's "Run probe" parameter. A message-thread timer in the
plugin picks that up and calls REAPER's native API.

| Check | Result |
|---|---|
| JUCE `VST3ClientExtensions::setIHostApplication` receives `IReaperHostApplication` | PASS |
| All needed functions resolve via `getReaperApi` | PASS |
| Probe runs on the JUCE message thread, which is REAPER's main window thread (thread IDs compared) | PASS |
| `SetTakeStretchMarker` creates markers from the GUI thread (0 -> 2, src 1.05 s at 1.00 s) | PASS |
| Take pitch (`D_PITCH`) edited from the GUI thread (+0.37 st) | PASS |
| Both edits form ONE undo step (`Undo_BeginBlock2` / `Undo_EndBlock2`) | PASS |
| One `Undo` restores both edits (markers 0, pitch 0.0) | PASS |

Ran twice in a row with all checks passing both times. With a brand-new test config, the
first launch stalls on REAPER's first-run dialogs; the script retries automatically.

The plugin never touches the API from `processBlock`. The host-set parameter is only a flag,
and a `juce::Timer` (message thread) acts on it.

## Not verified
- Whether the API works when the plugin runs in a **dedicated process** (the run-as mode
  can't be set by script). See `dedicated-process.md` for the 1-minute manual check.
- MIDI note edits from a plugin are not tested yet. They are in scope for Step 6/9 and use
  the same API path.
