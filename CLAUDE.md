# REAPER toolkit: notes for Claude

A personal mixing and mastering toolkit for REAPER. Repo: https://github.com/FrogJuice/reaper-toolkit (private).
New PC: run `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1` (see README).

## Parts
- **TK Master** (`plugins/master`, JUCE VST3). Profile-matching mastering.
  - Chain: match EQ (mid/side FIR) → dynamics match → gain → glue → [4× oversampled saturation → exciter] → true-peak limiter.
  - Spec: `shared/spec/master-v1.md`.
  - `tk_master_render.exe` is the same engine run offline, used by `glue/tests/test_master.py`.
- **TK Flag** (`plugins/flag`, JUCE VST3). Flags off-pitch and off-grid notes (audio and MIDI) and shows GLUE's flags. It also has nudge buttons. Spec: `shared/spec/flag-v1.md`.
- **GLUE** (`glue/tk_glue`, Python 3.12 in `glue/.venv`):
  - `project` (analyse a REAPER project through the Lua file bridge `glue/bridge/tk_bridge.lua`);
  - `fix` (plan → dry run → apply);
  - `watch` (answers TK Master's "Learn from GLUE");
  - `profiles` (builds family and era profiles from liked songs);
  - `mcp_server` (the `reaper-glue` MCP server, configured in `.mcp.json`, which `setup.ps1` writes).
- **CONTRIB** (`jsfx/`). JSFX send/view.
- **Shared formats.** Versioned specs and schemas in `shared/spec`.

## Hard rules (from the original spec)
- **Plugin boundaries:** plugins never talk to REAPER over a network and never run Python or ML. They read and write the shared files. FLAG may call REAPER's native API from the GUI thread only, never the audio thread.
- **Only GLUE drives REAPER** (render, markers, edits).
- **Every project edit:**
  - is non-destructive (stretch markers, take pitch, MIDI note edits);
  - touches only the flagged items, never the master or the whole-mix audio;
  - is one undo step;
  - has a dry-run mode that lists the changes first.
- **Never download, rip, decrypt, or save streamed audio.** Playback analysis keeps numbers only, in RAM.
- **Ask before installing anything system-wide.** Check what's already installed first.
- **Matchering is GPLv3:** reimplement, never copy. Personal use only.
- **Never show REAPER windows or dialogs during automated tests.** Use the hidden-desktop runner (`scripts/lib`).

## Where things live (per PC)
- **Profiles:** the repo's `profiles\` folder, in git. TK Master lists the `*.profile.json` files there. After rebuilding profiles (`python -m tk_glue.profiles build`), commit and push them so the other PC gets them.
- **Song library:** `<OneDrive>\ReaperToolkit\library` (stats cache, picks, job state; numbers only, no audio). It syncs through OneDrive and isn't in git. It's only needed to rebuild profiles.
- **Config:** `%APPDATA%\ReaperToolkit\config.json` holds `profiles_dir` and `library_dir`; `setup.ps1` writes it.
- **Plugins:** installed to `%LOCALAPPDATA%\Programs\Common\VST3`. Build with `scripts\build-plugins.ps1`, after closing REAPER (it locks the DLLs).
- **Bridge folder:** `%USERPROFILE%\.reaper-toolkit\bridge`. The Claude desktop app sees a private copy of `%APPDATA%`, so the bridge doesn't live there.
- **Python:** use `glue\.venv\Scripts\python.exe`. On Windows, `python3` can be the Store alias and hang.

## Gotchas learned the hard way
- **REAPER render and undo:**
  - `RENDER_SETTINGS` stems-of-selected = 3; 2 silently renders the master.
  - REAPER keeps plugin state in undo points, so a plugin must never write its own parameters (that creates undo points).
  - Test setups must be one undo block.
- **Hidden-REAPER tests:**
  - must open a saved `.rpp` (`-Project`), or exports fall back to `%APPDATA%`;
  - use Start-Job + the bridge + a Python driver.
- **JSFX:** EEL2 names are case-insensitive, `1e-12` literals don't parse, and srate must be re-checked in `@block`.
- **Shell:** writing files through bash heredocs can turn `\b` and `\n` escapes into control characters. Use Python with `chr(92)`, or the Write tool.
- **Scheduled tasks** start at below-normal priority. Long playback runs need above-normal and a console-less launcher (`scripts/marathon-launch.pyw`).

## Working style the user wants
- Do the work end to end without babysitting. Debug and retry on failure.
- Report what's done and what isn't verified, and never present a guess as fact.
- Prefer undoable actions. Nothing goes to an outside service without asking.
- `docs/step*-report.md` holds the history and test results for each step.
