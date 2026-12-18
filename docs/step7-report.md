# Step 7 report: GLUE v1, read-only (2026-11-20)

## Bridge choice
I evaluated the existing projects first; the details are in `shared/spec/bridge-v1.md`.
- **reapy-based bridges and MCP servers (not adopted).** These are python-reapy, bonfire-systems/reaper-mcp,
  itsuzef/reaper-mcp and reaper-mcp on PyPI. They need REAPER's "distant API": Python configured inside your
  REAPER plus a local socket. reapy's maintenance is split across forks.
- **File-based Lua bridges (the design adopted).** These are xDarkzx/Reaper-MCP and TwelveTake. A Lua script in
  REAPER exchanges JSON files with the outside process, with no network and no REAPER configuration. Those
  projects bundle 150+ tools, though, including destructive ones.
- **Decision: a minimal bridge of our own,** `glue/bridge/tk_bridge.lua`, with about 15 commands. That makes it
  easy to guarantee this project's rules: read-only by default, render settings and selection restored,
  "TK" markers only, one undo point, dry runs. I based the evaluation on the projects' own pages; I didn't run
  any of them.

## What exists
- **Bridge (`glue/bridge/tk_bridge.lua` + `glue/tk_glue/bridge.py`):**
  - Reads: project info, tracks, items, takes, the tempo map, MIDI notes (exact PPQ, time and QN), time-to-QN
    conversion through the tempo map.
  - Renders stems or the mix. Every render setting and the track selection are saved and restored.
  - Places markers: "TK …" only, one undo point, with a dry run.
- **`python -m tk_glue.project analyze`:**
  1. **Stems:** renders per-track stems of the audio tracks to a temp folder, which is **deleted afterwards (also
     on errors)**.
  2. **Audio analysis:** each stem is analysed:
     - Onsets and note segmentation: the C++ core shared with FLAG (`tk_flag_cli`).
     - Monophonic pitch: **librosa's pYIN** (including the HMM stage the plugin doesn't have), with cents read
       from the fundamental's spectral peak.
     - Polyphonic material: **Basic Pitch** (ONNX model via onnxruntime) transcribes the notes; each note's tuning
       is measured from its spectral peak. Basic Pitch's own pitch bends are 1/3 semitone, too coarse for 20-cent
       flags.
     - Onsets confirmed by a transcribed note keep full confidence.
  3. **MIDI tracks:** read directly from REAPER. Off-grid, out-of-key (key detected over all MIDI tracks) and
     **clashes between tracks**.
  4. **Sidecar:** writes `<project>.tk-analysis.json` next to the .rpp. Every flag has track, item and take GUIDs
     plus a suggested fix. It includes the **full-mix stats for MASTER** (`mix_stats`, tk.track_stats v1).
  5. **Markers:** coloured markers for notes and regions for timing ranges, named "TK pitch +32c Lead". All of
     them are one undo point, with a dry run.
- **New Python packages (project venv only; nothing system-wide):**
  - librosa 1.0.1, with numba, llvmlite and scikit-learn.
  - onnxruntime 1.32.0.
  - basic-pitch 0.4.0, installed with `--no-deps`: its pins exclude Python 3.12, so the old-numpy route was not
    used.
  - pretty_midi, mir_eval, resampy.
  - numpy stays 2.5.5, and the earlier tests still pass.

## Test: `scripts/test-step7.ps1`: 27/27 pass
**Test project:** built inside a hidden REAPER at 100 BPM, with 7 tracks:
- audio Lead, Bass and Drums;
- audio Pad, which is polyphonic with one detuned chord voice in about 30% of chords;
- MIDI Synth Lead, Synth Bass and Keys, using the Step 6 files.

| Track | Pitch precision / recall | Timing precision / recall |
|---|---|---|
| Lead (mono) | 100% / 100% (5/5) | 100% / 100% (9/9) |
| Bass (mono) | 100% / 100% (4/4) | 100% / 100% (5/5) |
| Drums | no pitch flags (correct) | 100% / 96% (24/25) |
| **Pad (polyphonic)** | **100% / 100% (10/10)**. FLAG alone doesn't attempt this. | 100% / 100% (2/2) |
| MIDI (3 tracks) | out-of-key exact (5/5) | off-grid exact (12/12); clashes 5/5 on each side |

- **Mono/poly detection:** Pad detected as polyphonic, the others as monophonic.
- **Key:** E minor detected.
- **Read-only guarantees:** render settings and track selection were identical after rendering stems; no undo
  point was added; the stem folder and mix render were deleted.
- **Sidecar and MASTER stats:** the sidecar validates against tk.analysis v1, and `mix_stats` validates against
  tk.track_stats v1 (−9.0 LUFS).
- **Markers:** the dry run listed 27 and placed 0. Placing them was exactly one undo point ("TK GLUE: 27 flag
  markers"), and one undo removed all of them.
- **Run time:** the whole analysis took about 65 s for a 35 s, 7-track project. Most of it is Basic Pitch and
  pYIN.

## Bugs found and fixed
1. **`RENDER_SETTINGS = 2`** (which I took to mean "stems") is silently turned into 0 (master mix) by REAPER 7.84.
   A probe showed **3** is the value for stems of selected tracks.
2. **pYIN pitch was offset by about +5 cents.** librosa's pitch grid starts at `fmin`, and 50 Hz isn't a note. With
   fmin = G1 the grid sits on equal temperament. Cents are now read from the spectral peak anyway.
3. **pYIN's voiced probability is low on bass** (about 0.2), so a 0.5 cut-off dropped every bass note.
   Confidence now uses pYIN's Viterbi voicing decision.
4. **Basic Pitch artifacts.**
   - It splits held notes and adds octave "ghosts", so split pieces are merged and octave ghosts dropped.
   - Chord tuning is measured only on notes of at least 0.25 s.
   - Result on the Pad: 12 flags with 2 false at first, then 10 with 0 false.
5. **Bridge reliability.** A new request file can be briefly unreadable (antivirus or indexer), so the bridge now
   retries. The test driver always tells REAPER to quit, even after a crash, and the test script stops only its
   own REAPER instance if one is left running.

## Not verified / caveats
- **The audio is synthetic.** Real vocals, guitars, bleed and reverb will do worse, especially polyphonic tuning.
- **Polyphonic out-of-key and clash checks** are done for MIDI only; audio chords are only tuning-checked.
- **Tempo:** only constant-tempo projects were tested. The code converts through REAPER's tempo map, but tempo
  changes weren't exercised.
- **Stem render times are synthetic.** Stems are rendered with track FX and fader. Very long projects
  will take real time to render and analyse.
- **The bridge runs as an action you start in REAPER** (`tk_bridge.lua`). It isn't installed into your REAPER yet.
  See "Using it".

## Using it
1. In REAPER, go to Actions > Load ReaScript, pick `A:\reaper-toolkit\glue\bridge\tk_bridge.lua`, and run it.
2. Then run:

```powershell
A:\reaper-toolkit\glue\.venv\Scripts\python.exe -m tk_glue.project analyze
```

Options: `--markers-dry-run` lists the markers without placing them; `--no-markers` skips them.
