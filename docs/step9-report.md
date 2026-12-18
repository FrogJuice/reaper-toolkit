# Step 9 report: integration (2026-11-20)

## What exists
1. **FLAG shows GLUE's flags** (purple rows) next to its own.
   - When GLUE flags the same MIDI note the same way FLAG already does, the GLUE copy is hidden, so each finding
     shows once.
   - Clashes, GLUE's audio flags and polyphonic results are always shown.
2. **FLAG's "nudge" buttons:** select a row, press **Preview nudge**, then **Apply nudge**. The **Nudge
   strength** setting runs 0–100 %.
   - **Preview** lists the exact change and changes nothing. **Apply** is refused unless the same change was
     previewed.
   - **The same native edits as GLUE's auto-fix,** through REAPER's API on the GUI thread (Step 0 proved this
     works): stretch marker, pitch envelope or take pitch, MIDI move or transpose.
   - Only the flagged item on FLAG's own track is touched, in **one undo step** ("TK Flag: nudge timing on Lead").
   - Works on FLAG's own flags and on GLUE's.
3. **TK Master: "Learn from GLUE"** asks GLUE for a full-mix analysis.
   - The plugin never runs Python or talks to REAPER over a network. It writes `<project>.tk-request.json`.
   - `python -m tk_glue.watch` (with the bridge running) renders the mix to a temp folder, analyses it, deletes the
     render, and writes `mix_stats` plus `mix_request_id` into the sidecar, keeping the flags.
   - TK Master sees its request id and uses the stats as its learned input. Then press Apply as usual.

## Test: `scripts/test-step9.ps1`: 17/17 pass
| Check | Result |
|---|---|
| FLAG analysed the Lead during a render | 9 timing + 5 pitch flags |
| GLUE's flags appear in FLAG | Lead: 9 + 5 GLUE flags. Synth Lead and Keys: 5 clashes each. |
| MIDI duplicates shown once | 13 GLUE MIDI rows hidden (8 off-grid + 5 out-of-key), FLAG's own 13 kept |
| Apply without a preview | refused, nothing changed |
| Nudge: live timing, live pitch, GLUE timing, GLUE pitch, MIDI timing, MIDI out-of-key | Each one: the preview listed the right edit; exactly that one item changed; the master was untouched; one undo step named for that flag type; undo restored the item byte-for-byte. MIDI flag counts went 8→7 and 5→4, then back on undo. |
| After all undos | no stretch markers left, take pitch 0 |
| Undoing a nudge keeps FLAG's playback flags | yes (see bug 1) |
| TK Master request → GLUE watcher → TK Master | Request file written. The watcher answered with the render + analysis and removed the request. The sidecar kept its flags, gained `mix_stats` and validates. TK Master's status became "learned". |

## Bugs found and fixed
1. **Undoing a nudge wiped FLAG's playback flags.** REAPER stores plugin state in every undo point, and
   restoring it rolled the flag list back to before the playback pass. FLAG now tags its saved state with an
   instance id. On an undo or redo inside the same session it keeps its current flags and restores only the
   parameters. Loading a project or copying the FX still restores the saved flags.
2. **The test driver read a stale status file**, so it nudged the wrong row number while the list was changing.
   The test now waits for each preview's own text and requires the preview and the undo name to match the flag
   type. The plugin always acts on the row it is given, and apply is refused if the previewed change differs.

## Not verified / caveats
- **Mouse use wasn't exercised by hand.** The buttons call the same functions as the host actions the test
  drives.
- **`python -m tk_glue.watch` has to be running** (with the bridge) for "Learn from GLUE". Otherwise TK Master
  waits up to 10 minutes and then says so.
- **Nudging is one flag at a time.** Batch fixing is GLUE's job (Step 8).
- **TK Master's pre-existing behaviour.** Its Apply button resets its own parameter, as built in Step 3. In REAPER
  that may add an "Edit FX parameter" undo point. FLAG was changed in Step 5 to avoid this; MASTER wasn't
  changed here.
