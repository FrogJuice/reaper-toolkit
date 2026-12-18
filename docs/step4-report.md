# Step 4 report: CONTRIB v1 (2026-11-20)

## What exists
- **`jsfx/tk_contrib_send.jsfx`:** one per track or bus. Audio passes through untouched.
  - Publishes 31 1/3-octave band powers (20 Hz to 20 kHz) into the shared gmem space `TK_CONTRIB`.
  - Its window shows a mini spectrum and a name field: click it to type a label.
  - The **Publish** switch removes the send from the chart.
- **`jsfx/tk_contrib_view.jsfx`:** usually on the master.
  - Stacked chart of who contributes what in each band. Two displays: **Share %**, or **Level + share**
    (bar height = total band level, split by share).
  - Averaging: **Live (1 s)** or **Long-term average** (counts only while playing or rendering).
  - **Reset** clears the averages.
  - Hover a band for the top 5 contributors with % and dB. Click a legend entry to highlight a track.
  - Images: `docs/step4-view-share.png`, `docs/step4-view-level.png`. Both were captured from the hidden
    test REAPER, with 41 and 36 sends.
- **`jsfx/tk_contrib_names.lua`** (optional): a toggle action that publishes track names to the chart
  every 0.5 s. It only writes into the shared memory and never edits the project.
  It's needed because REAPER 7.84 JSFX can't read their own track name (see Caveats).
- **Spec:** `shared/spec/contrib-v1.md` (memory layout, analysis, slot ownership).
- **Install:** `scripts/install-jsfx.ps1` copies the files into `%APPDATA%\REAPER\Effects\ReaperToolkit` and
  `\Scripts\ReaperToolkit`. It is per-user and was run. To undo it, delete those two folders.
- **Tests:** `scripts/test-step4.ps1` runs an isolated REAPER on a hidden desktop, then
  `glue/tests/step4_check.py`.
  - The hidden-desktop runner can now save PNGs of plugin windows (`-CaptureDir`), so GUIs can be checked
    without anything appearing on screen.

## Results: `scripts/test-step4.ps1` passes 15/15, and the 162 earlier pytest tests still pass

**Phase A:** a 1 kHz sine on track A and white noise on track B, long-term render.
| Check | Result |
|---|---|
| 1 kHz band goes to the sine track | **99.698%**. The share expected from the files is 99.698%: the noise really does hold 0.3% of that band. |
| Bands at least an octave from 1 kHz go to the noise track | at least **99.79%** |
| The view's own attribution matches | Yes: same top track and share in every band. |
| Sine level calibration | **-0.04 dB** |
| Noise bands vs a Python reference of the same estimator | within **0.034 dB** at 100 Hz and above, 0.17 dB in all bands |
| A second render after Reset gives the same result | within 0.11 dB |
| The names script publishes track names | "Sine A" and "Noise B" |

**Phase B:** 41 sends (31 band-centre sines, 9 noises, and a second send on track 1).
| Check | Result |
|---|---|
| B1, realtime playback: every send gets its own slot, and stale phase-A slots are freed | 41 of 41 |
| The view runs and draws | Yes: 193 window frames, 41 tracks seen. |
| B2, long-term render: each band's own sine track is the top contributor | 31 of 31 bands |
| Share for bands at 31 Hz and above | at least **94.7%** (the lowest is the 20 kHz band, where the 9 noise tracks matter most) |
| Speed with 41 instances | **about 23× realtime** (20 s rendered in 0.9 s) |
| B3: delete 5 sends while playing | Their slots are freed within about 3 s and the other 36 stay. |

## Bugs found and fixed during testing
1. **EEL2 rejects `1e-12` style numbers.** The parse error silently disabled the view's `@init` functions.
   It now uses decimals.
2. **EEL2 names are case-insensitive.** A local named `acc` shadowed the `ACC` buffer and broke long-term
   mode. The local was renamed, and the spec warns about it.
3. **Sample-rate change.** Sends created at the device rate (44.1 kHz) kept their tables while rendering at
   48 kHz. That stretched every band by 48/44.1, so noise read +0.37 dB high and sine energy moved into
   neighbouring bands. `@block` now rebuilds the tables whenever `srate` changes.
4. **Long-term mode counted silence after a render.** It now accumulates only while playing or recording.
5. **The names table's last entry overlapped the view summary.** The loop now stops one entry earlier.

## Not verified / caveats
- **Track names:** `get_host_placement` (7.84's "returns track name" changelog entry) accepts a third
  string argument but always returned an empty string in my probes. I couldn't find documentation for it:
  the forum thread is behind a browser check. Names therefore come from a typed label, the names script,
  or "Track N".
- **Double counting:** a send on a track **and** on the bus it feeds counts that audio twice. Use sends
  either on the sources or on their buses, not both. Two sends on one track also double that track (this
  is visible in band 0 of the test images).
- **Low bands:** 2.9 Hz FFT bins make the 20–31 Hz bands leaky. With sines in neighbouring bands, the
  owning track gets 88–97% there instead of 99%+.
- **Typing a label:** if typing a label in the send window triggers REAPER shortcuts, turn on "Send all
  keyboard input to plug-in" in that FX window's menu. This wasn't tested by hand.
- **Shares ignore correlation between tracks** (energy attribution). Two identical signals in phase sum
  to +6 dB but are shown as +3 dB of combined share.
- **Limits:** at most 128 sends per REAPER session; stereo only (a mono track's send sees L = R).
- **Not exercised by me:** mouse interaction (hover tooltip, legend click, the label editor) and how the
  window looks at 100% DPI. The images are from a scaled display.
- **All test audio is synthetic.**
