# Step 5 report: FLAG v1 (audio), 2026-11-20

## What exists
- **TK Flag VST3** (`plugins/flag/`), installed per-user to `%LOCALAPPDATA%\Programs\Common\VST3`.
  - Put it on a track and play (or render). It flags notes that are off pitch and onsets that are off the
    host grid. **Audio passes through untouched, and FLAG never edits the project.**
  - The list shows time, beat, type, deviation, confidence, source and detail. Click a row (or press Enter)
    to move REAPER's edit cursor there.
  - Settings: thresholds (cents, ms), minimum confidence, grid (1/4 to 1/32, 1/8T, 1/16T) and A4. Changing
    any of them re-filters instantly, without replaying.
  - **Show low confidence:** reveals hidden flags (polyphonic, percussive, legato).
  - **Passes:** playing a section again replaces that section's flags.
  - **Saving:** flags are saved with the project.
  - **GLUE sidecar:** if `<project>.tk-analysis.json` exists, this track's GLUE flags appear in the same
    list (purple). It is re-read when the file changes.
  - **Export** writes `<project>.tk-flags.<track GUID>.json` (tk.analysis v1, schema-valid). Each flag has
    item/take GUIDs and a suggested fix for Step 8.
- **Threads:**
  - The audio thread only copies samples and the host position (time, PPQ, tempo).
  - A worker thread runs the analysis.
  - All REAPER API calls (names, GUIDs, project path, edit cursor) happen on the GUI thread.
- **`tk_flag_cli`:** the same analysis core run offline over a WAV file. The test suite and GLUE can use it.
- **Spec:** `shared/spec/flag-v1.md`. Screenshot: `docs/step5-flag-window.png` (from the hidden test REAPER,
  with 2 GLUE rows loaded).

## Method (details in the spec)
- **Pitch:** YIN with pYIN's probabilistic thresholds (stage 1). pYIN's HMM stage is not implemented; notes
  are segmented by rules: energy onsets, confirmed pitch changes, gaps.
- **Onsets:** full-band and high-frequency energy envelopes at about 1.3 ms resolution, plus pitch-change
  onsets for legato notes.
- **Timing:** the deviation is the onset's PPQ minus the nearest grid line, converted to ms at the host's
  tempo.
- **Polyphony:** material that looks polyphonic gets low confidence, so it is hidden by default. Fast-decaying
  "notes" (drum tones) count as percussive and get low pitch confidence.

## Results: `scripts/test-step5.ps1 -Pluginval`
Test audio: 15 synthetic files (5 kinds × 3 seeds), 48 kHz.
- Planted pitch errors are 28–45 cents and clean notes are within ±8 c.
- Planted timing errors are 20–45 ms (early or late) and clean hits are within ±3 ms.
- Detection runs at the defaults (pitch 20 c, timing 15 ms, min confidence 0.5, 1/16 grid).

**Scoring:**
- A flag counts as correct only if it lands on a planted event with the right sign.
- Precision = correct flags ÷ all flags shown. Recall = planted errors found ÷ planted.

### TK Flag inside REAPER (render pass), per kind of audio
| Audio | Pitch precision | Pitch recall | Timing precision | Timing recall |
|---|---|---|---|---|
| Synth lead (64 notes/file, some vibrato) | 100% (33/33) | 97.1% (33/34) | 100% (40/40) | 95.2% (40/42) |
| Bass (55–165 Hz) | 100% (22/22) | 100% (22/22) | 100% (35/35) | 100% (35/35) |
| Vocal-like (vibrato, pitch scoops, 30 ms attacks) | 100% (24/24) | 100% (24/24) | 100% (24/24) | 100% (24/24) |
| Drums (kick/snare/hat/tom) | no pitch flags (correct) | – | 100% (48/48) | 92.3% (48/52) |
| Chords (polyphonic) | no pitch flags (correct) | – | see below | see below |
| **All** | **100%** | **98.8% (79/80)** | **100%** | **87.1%** overall; **96.1%** excluding chords |

- **Chords:** 94 of 98 onsets are labelled polyphonic, and 16 of the 17 planted timing errors are found but
  marked low-confidence. They're hidden by default and appear with "Show low confidence" on.
- **Plugin vs offline CLI:** identical flags on all 15 files (100% match).

### The same file (lead_s1) under other conditions
| Pass | Pitch P/R | Timing P/R | Same flags as the render pass |
|---|---|---|---|
| Realtime playback (no render) | 100 / 90% | 100 / 94.1% | 100% |
| Project at 44.1 kHz (REAPER resamples) | 100 / 90% | 100 / 88.2% | 92% |
| Replaying the first 5 s again | 100 / 90% | 100 / 88.2% | 96%; first 4.4 s 9 → 9 flags, no duplicates |

### Measurement accuracy (all events, offline CLI, all seeds)
| Audio | Pitch error (median / 95th pct) | Onset error (median / 95th pct) | Onset bias |
|---|---|---|---|
| Lead | 0.02 / 0.12 c | 3.0 / 5.1 ms | +3.0 ms (6 ms attacks) |
| Bass | 0.01 / 0.05 c | 1.8 / 3.0 ms | +1.8 ms |
| Vocal | 1.8 / 3.0 c (vibrato) | 5.5 / 7.0 ms | +5.5 ms (30 ms attacks) |
| Drums | – | 0.3 / 0.9 ms | −0.3 ms |

### Other checks (29/29 pass)
- Every export validates against `analysis.v1.schema.json`.
- **Jump:** jumping to flags #3 and #7 puts the edit cursor exactly at their start (within 1 µs).
- **Clear** empties the list.
- **GLUE sidecar:**
  - It loads this track's 2 flags and ignores the 1 on another track.
  - "Show GLUE flags" off hides them, and deleting the file unloads them.
- **State:** copying the FX to another track keeps the flag list (25 = 25 flags, 63 = 63 notes).
- **No undo points:**
  - A playback pass adds no undo points. An undo point set just before playback is still the latest one
    afterwards.
  - A control parameter edit does replace it, which proves the check can see one.
- **pluginval** at strictness 10: SUCCESS. **pytest:** 169 pass (162 earlier + 7 new FLAG tests, including
  block-size independence and A4 retuning).

## Bugs found and fixed while testing
1. **Low notes caused hundreds of fake onsets.** A bass waveform makes a 4 ms energy envelope ripple. The
   detector now compares against the *mean* of the preceding window, not the minimum.
   Bass pitch recall went from 9% to 100%.
2. **Hi-hat over a kick tail wasn't detected.** A second, high-frequency-weighted envelope was added.
3. **Legato / overlapping notes had no onset.** Pitch-change onsets were added; their 13.5 ms lag was measured
   and removed. Lead timing recall went from 76% to 95%.
4. **Drum tones produced pitch flags.** A synthetic kick settles at 50 Hz, 35 c off G1. Fast-decaying notes now
   get low confidence. The decay check ignores the final 30 ms, so a short note's normal release isn't
   mistaken for a drum.
5. **Noise looked polyphonic.** Snares and hats were read as chords, which hid valid timing flags. A frame now
   counts as chord-like only if its period is stable.
6. **Plugin-initiated parameter changes.** The first version reset its trigger parameters and published
   counters by writing parameters. REAPER records those as "Edit FX parameter" undo points.
   - The plugin now never writes parameters: actions fire on the host's change.
   - The counts the tests need come from a status file that is off unless `TK_FLAG_STATUS_DIR` is set.
   - Whether the plugin itself had been creating undo points wasn't isolated; the test's own parameter sets
     also create them. Either way, it's now impossible by construction.
7. **The test project wasn't saved.** The first test run had no project path, so 17 exports went to the
   fallback folder in my real `%APPDATA%\ReaperToolkit\flag-exports`. I moved them to
   `build\step5\stray-appdata-exports` and removed the empty folder. The test now opens a saved `.rpp` and
   stops if it isn't one.

## Not verified / caveats
- **Test audio is synthetic.** There are no real recordings yet: no real vocals, guitars or room sound. Expect
  lower numbers on real material, especially breathy vocals, distorted guitars and dense mixes.
- **The planted errors are well clear of the thresholds** (≥ 8 c and ≥ 5 ms margins). The accuracy table shows
  how close to a threshold it can resolve.
- **Notes at ±50 cents** are ambiguous: without a key or reference, a note 60 c sharp reads as 40 c flat of the
  next note. Step 6's key detection and Step 7's GLUE analysis can help.
- **Remaining misses:**
  - Drums: flams, where an early hit lands 60–100 ms after a hit whose tail masks it.
  - Lead: one 61 ms note cut short by an overlapping early note.
- **Onset bias depends on the attack** (−0.3 to +5.5 ms). A constant bias across a take doesn't create flags at
  15 ms, but very slow attacks (pads, bowed strings) will read late.
- **Swing and intentional pushes** are flagged like any deviation. There's no swing or groove template yet.
- **Untested conditions:**
  - Tempo changes inside a project.
  - Sample rates above 48 kHz.
  - Running in a dedicated process.
  - Mouse clicking in the real list, which I can't do on the hidden desktop. The click calls the same function
    as the tested "Jump to flag #" parameter.
- **Polyphonic pitch** isn't attempted (as specified). Step 7's GLUE does that.
