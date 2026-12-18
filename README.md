# reaper-toolkit (personal)

| Dir | What |
|---|---|
| `plugins/` | JUCE VST3s (CMake). `hello/` = Step 0 hello-world + REAPER-API probe. `common/` = shared C++ (REAPER host access; analysis core from Step 1). |
| `glue/` | Python: offline analysis, profile building, REAPER automation, MCP server (later). |
| `jsfx/` | CONTRIB analyzer (Step 4). |
| `shared/` | Versioned format specs (`spec/`) and test vectors (Step 1). |
| `third_party/` | Submodules: JUCE 9.0.5, justinfrankel/reaper-sdk. |
| `scripts/` | Build and test entry points. |

## Set up on another PC
```powershell
git clone --recurse-submodules https://github.com/FrogJuice/reaper-toolkit.git
cd reaper-toolkit
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```
- **What it does:** checks for Python 3.12, VS 2022 Build Tools (C++) and REAPER, and stops with download links if any is missing. Then it:
  - creates `glue\.venv` from `glue\requirements-lock.txt`;
  - regenerates the test audio;
  - builds and installs TK Master and TK Flag;
  - installs the JSFX and REAPER scripts;
  - writes `%APPDATA%\ReaperToolkit\config.json`, pointing at the repo's `profiles\` and `<OneDrive>\ReaperToolkit\library`;
  - writes `.mcp.json` for that folder;
  - runs a test pass.
- **Per-user only:** nothing is installed system-wide, and it's safe to run again.
- **Options:**
  - `-SkipBuild` while REAPER is open;
  - `-ProfilesDir <folder>` / `-LibraryDir <folder>` to use other locations.
- **Profiles** are in git (`profiles\`), so the clone includes them. After rebuilding them, commit and push.
- **The song library** (the analysis cache, only needed to rebuild profiles) is in OneDrive. Sign in to the same OneDrive and it syncs.
- **Not in git:**
  - `third_party/tools` (pluginval, only needed for the validation scripts);
  - `shared/test_vectors/generated` (recreated by the setup script);
  - `.mcp.json` (this PC's paths).

## Build
```powershell
git submodule update --init
.\scripts\build-plugins.ps1            # Release, installs to %LOCALAPPDATA%\Programs\Common\VST3
```
Needs VS 2022 Build Tools (MSVC + its bundled CMake/Ninja). Nothing else is system-wide.

## Test (Step 0)
```powershell
.\scripts\test-hello-in-reaper.ps1     # isolated REAPER instance, prints PASS/FAIL
```

See `docs/step0-report.md` and `docs/dedicated-process.md`.

## Per-user config
`%APPDATA%\ReaperToolkit\config.json` (format `tk.config` v1) tells GLUE and MASTER where shared
files live. `profiles_dir` is the repo's `profiles/` folder (in git;
profiles are small JSON with no audio).

## Step 2: profile builder
`python -m tk_glue.profiles import --csv <liked.csv>` → `picks` → (edit `picks_review.csv`) → `approve` →
`analyze [--music-dir D] [--playback]` → `build`. One-off: `oneoff --name X --file a.wav`.
Workspace: `library_dir` from the config, default `<profiles_dir>/../library` (stats only, no audio). Spec: `shared/spec/profile-builder-v1.md`.
Spotify setup: `docs/step2-spotify-setup.md`. Tests: `.\scripts\test-step2.ps1 [-Hardware]`.

## Step 4: CONTRIB (JSFX)
- Put **TK Contrib Send** on each track or bus to compare, and **TK Contrib View** on the master.
- Optionally, run `Scripts/ReaperToolkit/tk_contrib_names.lua` (Actions > Load ReaScript) so the chart
  shows track names.
- Install or update with `.\scripts\install-jsfx.ps1` (per-user REAPER folder). Test with
  `.\scripts\test-step4.ps1`.
- Report: `docs/step4-report.md`. Memory layout: `shared/spec/contrib-v1.md`.

## Step 5: FLAG (audio)
- Put **TK Flag** on a track and play the song (or render it). Pitch and timing flags appear in its list.
  Click a row to move the edit cursor there. Audio passes through untouched, and FLAG never edits the
  project.
- Thresholds (cents, ms), minimum confidence, grid (1/4 to 1/32, triplets) and A4 are all adjustable.
  Changing them re-filters the flags without replaying.
- If GLUE wrote `<project>.tk-analysis.json`, this track's flags from it show in the same list.
  **Export** writes this track's flags as `<project>.tk-flags.<track GUID>.json`.
- Built and installed by `.\scripts\build-plugins.ps1`. Test with `.\scripts\test-step5.ps1 [-Pluginval]`.
- Report: `docs/step5-report.md`. Spec: `shared/spec/flag-v1.md`.

## Step 6: FLAG for MIDI
- Put TK Flag **before** the instrument on a MIDI track. It reads that track's MIDI items exactly (no playback
  needed) and flags off-grid notes and out-of-key notes. The key is detected, or set with the Key selector.
- Clashes between MIDI tracks come from GLUE through the sidecar.
- Test: `.\scripts\test-step6.ps1 [-Pluginval]`. Report: `docs/step6-report.md`.

## Steps 7–9: GLUE and integration
1. **Start the bridge:** in REAPER, run `glue/bridge/tk_bridge.lua` once (Actions > Load ReaScript). It's
   file-based, with no network. Spec: `shared/spec/bridge-v1.md`.
2. **Analyse** (Step 7):

   ```powershell
   glue\.venv\Scripts\python.exe -m tk_glue.project analyze
   ```

   This writes the sidecar next to the project, places "TK …" markers as one undo step, and adds the full-mix
   stats for TK Master.
3. **Fix** (Step 8), dry run first, one undo step:

   ```powershell
   glue\.venv\Scripts\python.exe -m tk_glue.fix plan --strength 0.7
   glue\.venv\Scripts\python.exe -m tk_glue.fix dry-run
   glue\.venv\Scripts\python.exe -m tk_glue.fix apply
   ```

4. **Integration** (Step 9):
   - FLAG shows GLUE's flags. Its **Preview / Apply nudge** buttons fix one flag natively.
   - TK Master's **Learn from GLUE** needs this running:

   ```powershell
   glue\.venv\Scripts\python.exe -m tk_glue.watch
   ```

- Tests: `.\scripts\test-step7.ps1`, `test-step8.ps1` and `test-step9.ps1` (hidden REAPER).
- Reports: `docs/step7-report.md`, `step8-report.md` and `step9-report.md`.

## Step 10: MCP server (Claude can call GLUE)
- `glue/tk_glue/mcp_server.py` speaks MCP over stdio, with no network and no extra packages.
- Tools: `project_status`, `analyze_project`, `worst_flags`, `dry_run_fixes`, `apply_fixes` (needs the dry
  run's `plan_hash`; one undo step) and `build_profile`.
- `.mcp.json` registers it as `reaper-glue` for Claude Code sessions opened in this folder; approve it on first use.
- The REAPER tools need the bridge running (step 1 above). Its folder is `%USERPROFILE%\.reaper-toolkit\bridge`.
- Test: `.\scripts\test-step10.ps1`. Report: `docs/step10-report.md`.
