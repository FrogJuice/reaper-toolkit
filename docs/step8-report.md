# Step 8 report: GLUE auto-fix (2026-11-20)

## What exists: `python -m tk_glue.fix`
1. **`plan --strength 0.7 [--types timing,pitch,midi] [--reject g0003,...]`**
   - Writes `<project>.tk-fixplan.json`: one op per fixable flag, each with `"accept": true/false`. Edit the file
     to accept or reject individual flags.
   - Flags with no automatic fix are listed as **manual** with a reason:
     - polyphonic pitch (one chord voice can't be retuned non-destructively);
     - clashes (which note is "wrong" is a musical decision);
     - low confidence;
     - out-of-key at strength below 50%.
2. **`dry-run`:** REAPER checks every op against the current project (the item, take or note must still match
   what was analysed) and lists the exact change. **Nothing changes.**
3. **`apply`:** refused unless **that exact plan** passed a dry run.
   - Then **one undo point** ("TK GLUE: fix N flags").
   - Only the takes in the plan are touched, never the master or whole-file audio.
   - Sidecar statuses become `fixed` or `rejected`.
- **Edits** (`glue/bridge/tk_bridge_fix.lua`), all non-destructive:
  - **Audio timing:** a stretch marker at the onset, moved by strength × deviation toward the grid, with anchor
    markers either side, so only that note's neighbourhood moves. Anchors are at most 120 ms away and never
    overlap the next fix.
  - **Audio pitch:** a take pitch-envelope bump over the note with 4 ms ramps, or take pitch if the note fills the
    item.
  - **MIDI:** move the note by ticks, or transpose it to the nearest in-key note.

## Test: `scripts/test-step8.ps1`: 20/20 pass
**Setup.** The same project as Step 7 inside a hidden REAPER:
- GLUE analyses it and plans at strength 100%.
- One audio flag and one MIDI flag are **rejected** on purpose.
- Plan size: 66 ops (64 accepted) plus 20 manual: 10 polyphonic pitch and 10 clash sides.

**Before/after deviation of the fixed flags** (re-analysed after applying, at threshold 0):
| Fix | Flags | Median before | Median after | Worst after |
|---|---|---|---|---|
| Audio timing (stretch markers) | 39 | 30.9 ms | **0.6 ms** | 3.2 ms |
| Audio pitch (pitch envelope) | 9 | 33.1 c | **2.0 c** | 10.0 c |
| MIDI timing (note move) | 12 | 29.4 ms | **0 ms** | 0 ms |
| MIDI out-of-key (transpose) | 4 | 1 st | **0** | 0 |

| Check | Result |
|---|---|
| `apply` before a dry run | refused |
| Dry run | every op validated and listed; items, master and undo history unchanged |
| Apply | 64 applied and 2 rejected skipped, in **one undo point**. Only the 6 targeted items changed; the master and the unflagged item are untouched. |
| Rejected flags | still there and unchanged (37.3 ms and 1 semitone) |
| Strength 50% | about half the deviation left: median ratio 0.49 (audio timing), 0.50 (MIDI) |
| **Full undo** | Every item chunk and the master chunk are **identical** to before. The saved .rpp is **byte-identical** to the control, a plain native REAPER edit plus undo, apart from the save timestamp in the first line. |

## About "byte-identical"
- **The saved file isn't strictly byte-identical to the save before the fix.** After a full undo it differs by
  7 lines: `LANEREC -1 -1 -1 0`, a default-valued per-track line.
- **The cause is REAPER, not the fix.** REAPER adds or drops that line whenever it restores a project from undo
  history. The control shows it: a plain native edit (toggle a track's mute) plus undo produces exactly the same
  7-line difference.
- **What the test proves:**
  - GLUE's fix plus undo leaves the saved project byte-identical to what REAPER's own edit plus undo leaves.
  - Every item, take and track chunk matches the original.
  - A second fix-and-undo cycle differs from the first only in those same LANEREC lines.
- **Another real effect:** REAPER's undo restores the state of the **previous undo point**. Changes made without
  an undo point, such as a script setting a track volume, are rolled back by an undo. That happened in my first
  test setup; the setup is now one undo block. This is how REAPER undo works for any edit.

## Not verified / caveats
- **Stretch markers on takes that already have stretch markers are refused** in v1, because their source
  mapping isn't handled.
- **Audio pitch fixes rely on REAPER's pitch shifter** (élastique, real time). Artifacts weren't evaluated by ear,
  and the worst residual was 10 cents.
- **Overlapping notes in one pitch envelope** aren't handled specially.
- **Synthetic material only.**
