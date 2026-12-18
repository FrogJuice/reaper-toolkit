# Step 6 report: FLAG for MIDI (2026-11-20)

## What exists
- **TK Flag on a MIDI track:**
  - **Reading MIDI:** FLAG accepts MIDI and passes it through untouched, so it can sit **before an
    instrument**. It reads its own track's MIDI items through REAPER's API on the GUI thread. Positions are
    therefore **exact** and need no playback. It re-reads whenever the project changes.
  - **Off-grid notes:** flagged against the selected grid and the timing threshold, with exact ms. The
    suggested fix moves the note by a tick amount.
  - **Out-of-key notes:** checked against a key that is **detected** (Krumhansl-Kessler, duration-weighted),
    **set by hand** (24 keys), or **off**. The suggested fix moves the note to the nearest in-key note. Minor
    means natural minor plus the raised 7th (harmonic minor).
  - **Clashes against other MIDI tracks:** computed by GLUE (`glue/tk_glue/midi_analysis.py`) and shown in
    FLAG from the sidecar. A clash is notes on different tracks that overlap for at least a 16th note at a
    minor 2nd, minor 9th or minor 16th; a major 7th is treated as a normal chord colour. Each clash shows on
    both tracks.
- **GLUE MIDI analysis:** the same rules in Python, plus a small MIDI file reader and writer, and a CLI that
  writes clash flags into the sidecar.
- **Spec:** the MIDI section of `shared/spec/flag-v1.md`.

## Test: `scripts/test-step6.ps1 -Pluginval`: 30/30 pass, pluginval strictness 10 passes
**Planted-error MIDI files:** three tracks (Lead, Bass, Keys), E minor, 100 BPM, 8 bars.
- **Off-grid:** 8 lead notes and 4 bass notes moved 20–45 ms. Another 10 notes moved ≤ 3 ms, which must not be
  flagged.
- **Out-of-key:** 5 lead notes changed to out-of-key pitches.
- **Clashes:** 5 lead notes held against a chord tone a semitone (or minor 9th) away.

| Check | Result |
|---|---|
| FLAG off-grid, per track (exported flags) | Lead 8/8, Bass 4/4, Keys 0/0 flagged. **Precision and recall 100%, 0 false.** |
| FLAG out-of-key | Lead 5/5, 0 false |
| Detected key, per FLAG instance (each sees only its own track) | E minor on all 3 tracks (confidence 1.0) |
| Key set to C major | 15 lead notes flagged instead of 5 (F#, B and so on), so the setting is used |
| Key off | 0 out-of-key flags |
| GLUE on the same files | Off-grid and out-of-key exact. **Clashes 5/5**, with exactly one matching flag on Keys for each. |
| GLUE run from REAPER, sidecar to FLAG | FLAG shows 5 clashes on Lead, 5 on Keys, 0 on Bass |
| Live re-read | Moving one note by 40 ms (one undo block) gives one more flag. Undo gives the original count. |
| Jump to flag #1 | The edit cursor goes to the flag |
| MIDI passes through FLAG to ReaSynth | The render with FLAG is identical to the render without it (difference below −90 dB; measured as exactly 0) |
| Every MIDI flag in the export | Has item and take GUIDs, note index and suggested fix, and validates against tk.analysis v1 |

- **Step 5 regression after the MIDI changes:** `test-step5.ps1` still passes. **pytest:** 174 pass (169 plus 5 new
  MIDI tests).

## Bugs found while testing
- **A fixture bug, not a code bug:** my generator added a small extra shift to one planted bass note. Plugin and
  GLUE both "missed" it in the same way, which pointed at the fixture.
- **One MIDI tick is 0.625 ms at 960 PPQ and 100 BPM,** so measured offsets differ from planted ones by up to
  0.31 ms. The tests allow for that.

## Not verified / caveats
- **Live MIDI isn't analysed.** FLAG reads MIDI **items**; MIDI arriving live (an armed MIDI keyboard, or MIDI
  routed from another track) passes through but isn't analysed.
- **Key detection is one key for the whole track.** Key changes aren't modelled.
- **Out-of-key is literal.** Chromatic passing notes and borrowed chords get flagged too; it's a diagnostic.
- **Clash rules are simple:** minor 2nd and 9th only, at least a 16th-note overlap. No voice-leading or
  harmonic context.
- **The planted errors are synthetic.**
