# FLAG v1 (audio): TK Flag VST3

Source: `plugins/flag/`.
- `FlagCore.*`: the analysis core. No JUCE, threads or REAPER.
- `FlagProcessor.*` and `FlagEditor.*`: the plugin.
- `tk_flag_cli.cpp`: the same core run offline over a WAV file.

FLAG **only flags**. Audio passes through untouched, and it never edits the project.

## Threads (hard rule: REAPER's API on the GUI thread only)
| Thread | Does | Never does |
|---|---|---|
| Audio | Downmix to mono; copy the samples and the host position (project time, PPQ, tempo) into a lock-free FIFO. | Analysis, allocation, locks, REAPER API calls |
| Worker | Runs the analysis core on the FIFO and hands finished notes and onsets over under a mutex. If no audio arrives for 0.3 s, it ends the pass. | REAPER API calls |
| GUI (10 Hz timer) | Collects results. Calls REAPER for the track name and GUID, item and take GUIDs, the project path and the edit cursor. Loads the GLUE sidecar, builds the flag list and runs the host actions. | Audio work |

The plugin never writes a parameter itself, because REAPER records plugin-initiated parameter changes as
undo points. The test checks that a playback pass leaves REAPER's project state-change count unchanged.

## Analysis core v1
- **Pitch: YIN.**
  - The difference function is computed by FFT. The window is W = the next power of two ≥ fs/50 Hz, which is 1024 at 44.1 and 48 kHz. Hop = W/4 (5.3 ms at 48 kHz).
  - Then the cumulative-mean-normalised d′, and parabolic interpolation.
- **pYIN, first stage only.**
  - The YIN threshold is drawn from a Beta(2, 11.33) prior (mean 0.15). Each dip in d′ gets the probability mass of the thresholds that would choose it. Voicing probability is the total mass.
  - The candidate with the most mass wins.
  - pYIN's second stage (HMM/Viterbi) is **not** implemented. Notes are segmented by rules instead (below).
- **Voiced frame:** probability ≥ 0.5, level ≥ −55 dBFS, f0 between 50 and 1100 Hz.
- **Onsets:** two energy envelopes, full band and pre-emphasised (x[n] − x[n−1]).
  - Blocks are fs/750 (≈1.3 ms) with 3-block smoothing (4 ms).
  - Trigger: a rise of ≥ 9 dB over the **mean** of the preceding 4–20 ms. (The minimum was fooled by the ripple of low notes.) Lock-out after a trigger: 30 ms.
  - The onset time is where the smoothed power has risen by 5% of (peak − background), corrected for the smoothing delay.
- **Pitch-change onsets** (legato or overlapping notes with no energy rise):
  - Fired when the pitch moves more than 0.6 semitone for 3 stable frames, the previous note lasted at least 8 frames, and no energy onset is within 60 ms.
  - The time is corrected by 0.63·W (13.5 ms at 48 kHz), which was measured.
  - Confidence is 0.55. They are emitted only if the new note is confirmed and isn't percussive.
- **Notes:**
  - An energy onset or a confirmed pitch change ends a note; so do 4 unvoiced frames.
  - Notes shorter than 70 ms are dropped.
  - The first 30 ms and the last 10 ms are skipped, as are frames more than 0.6 semitone from the median.
  - Deviation = median pitch − nearest equal-tempered note, in cents.
- **Confidence (pitch):**
  - `(1 − 3·median d′) · sqrt(min(1, frames/12)) · clamp(1 − spread/80 c, 0.2, 1) · (1 − outlier fraction)`.
  - × 0.4 if the note is percussive (level falling faster than 40 dB/s).
  - Capped at 0.3 if the note is polyphonic.
- **Confidence (timing):** 0.6 to 1.0, scaling with rise strength. Pitch-change onsets get 0.55; polyphonic onsets are capped at 0.45.
- **Polyphony:**
  - Over about the last 2 s of loud frames, it counts "poly-like" frames: d′ between 0.15 and 0.55 with the same period as the previous frame. Noise has a random period, so it isn't counted.
  - If more than 50% of those frames are poly-like, notes and onsets are labelled polyphonic (low confidence; GLUE handles those better). A note with a median d′ above 0.2 is also polyphonic.
- **Tuning:** analysis is always at A4 = 440 Hz. The A4 parameter retunes notes when the flags are built.

## Flags (`buildFlags`, shared by the plugin and the CLI)
- **Pitch:** |cents| > *Pitch threshold* (default 20).
- **Timing:** |onset − nearest grid line| > *Timing threshold* (default 15 ms).
  - The grid comes from the host's PPQ and tempo at the onset. Choices: 1/4, 1/8, 1/16 (default), 1/32, 1/8T, 1/16T.
- Flags below *Min confidence* (default 0.5) are hidden unless *Show low-confidence flags* is on.
- **Passes:** a new playback pass replaces the earlier flags in the time range it covers.

## Parameters
| Group | Parameters |
|---|---|
| Analysis and display | Analyze during playback, Pitch threshold, Timing threshold, Min confidence, Grid, Tuning A4, Show low-confidence flags, Show GLUE flags |
| Host actions (fire when the host changes the value) | Clear live flags (0→1), Export flags (0→1), Jump to flag # (to a new value n > 0; 1-based, in list order) |

## Files
- **GLUE sidecar (read):** `<project>.tk-analysis.json` next to the `.rpp` (tk.analysis v1).
  - Re-read when it changes; checked every 2 s.
  - Shows flags whose `track_guid` matches this track. Skips status `fixed` and `rejected`.
- **Export (write, on demand):** `<project>.tk-flags.<TRACK-GUID>.json` next to the `.rpp`.
  - tk.analysis v1, this track's live flags as shown.
  - For each flag: item and take GUIDs (looked up on the GUI thread), `source` audio_mono or audio_poly, and `suggested_fix`. The fix is a take_pitch of −cents/100 semitones or a stretch_marker of −dev seconds; Step 8 applies it, never this plugin.
  - Unsaved project: `%APPDATA%\ReaperToolkit\flag-exports\unsaved.tk-flags.<GUID>.json`.
- **Status (tests only):** with `TK_FLAG_STATUS_DIR` set, it writes `flag-status-<GUID>.json` (counts, last jump time). It is off otherwise.
- **State:** parameters plus up to 20,000 live notes and onsets are saved in the project, so flags survive reopening.

## Limits
- Monophonic pitch. Polyphonic material is labelled low-confidence and not pitch-flagged by default.
- The grid is in quarter-note PPQ, so time-signature changes don't matter. Tempo comes from the host for
  every block. Only constant-tempo projects were tested.
- Swing or intentional pushes are flagged like any other deviation.
- Timing depends on the attack: onsets read 0.3 ms early (drums) to 5.5 ms late (30 ms vocal-like attacks) on the test material.

## MIDI (Step 6)
- FLAG accepts MIDI and passes it through untouched, so it can sit **before an instrument**. The test checks that a
  ReaSynth render is identical with and without FLAG.
- It reads its own track's MIDI items through REAPER's API on the GUI thread (`MIDI_GetNote`, project QN through the
  tempo map), so positions are **exact**, with no playback needed. It re-reads whenever the project changes
  (`GetProjectStateChangeCount`).
- **Off-grid:** |note start − nearest grid line| > the timing threshold, in ms at the tempo at that note.
  Confidence 1. Fix: `midi_note_move` by the tick difference.
- **Out-of-key:**
  - The key comes from the **Key** parameter: Auto (Krumhansl-Kessler, duration-weighted; confidence = margin over
    the runner-up), Off, or one of the 24 keys.
  - Major = Ionian. Minor = natural minor plus the raised 7th (harmonic minor).
  - Fix: `midi_note_pitch` to the nearest in-key note.
- **Clashes** need other tracks, so GLUE computes them (`glue/tk_glue/midi_analysis.py`) and FLAG shows them from the
  sidecar.
  - A clash is notes on different tracks that overlap for at least a 16th note at a minor 2nd, 9th or 16th. A major
    7th is not counted: it's a normal chord colour.
- GLUE MIDI rows that duplicate one of FLAG's own MIDI rows (same type, same note start within 2 ms) are hidden, so
  each finding shows once.

## Nudge (Step 9)
- Select a row, press **Preview nudge**: the exact change is listed and nothing changes. Then press **Apply nudge**.
- Apply is refused unless the last preview was for the same flag, at the same strength, with the same change text.
- The **Nudge strength** parameter (0–100 %) scales the correction.
- **Edits.** Native REAPER API, GUI thread, ONE undo point ("TK Flag: nudge …"), only the flagged item on this
  track:

| Flag | Edit |
|---|---|
| Timing (audio) | Stretch marker at the onset, plus anchors at ±min(120 ms, room in the item). Takes that already have stretch markers are refused in v1. |
| Pitch (audio) | Take pitch envelope bump over the note (4 ms ramps), or take pitch if the note fills the item. |
| MIDI timing / out-of-key | Move or transpose that note, after checking it is still at the flagged time. |

- **Not nudgeable:** polyphonic pitch and clashes.
- **Host actions:** "Preview nudge flag #" and "Apply nudge flag #", fired on a change to n > 0.
