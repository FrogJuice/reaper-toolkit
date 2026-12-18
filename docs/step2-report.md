# Step 2 report: GLUE profile builder (2026-11-19)

## What exists
- **Code:** `glue/tk_glue/profiles/`, run with `python -m tk_glue.profiles ...`. Commands:
  - `import`: reads the CSV, assigns families and writes suggestions for untagged tracks.
  - `picks`, then `approve`: you review the picks before anything is analyzed.
  - `analyze`: uses local files and/or Spotify playback. It can be resumed and accepts `--until`.
  - `build`: writes the family profiles and the coverage report.
  - `oneoff`: builds a profile from specific files or tracks.
  - `agree`: compares a file you own with its Spotify playback.
  - `spotify-login`, `preflight`, `calibrate`.
- **Families:** `shared/config/families.v1.json` maps your 385 tags to 8 families. You can edit it.
- **Spec:** `shared/spec/profile-builder-v1.md`. Spotify setup: `docs/step2-spotify-setup.md`.
- **Workspace:** `OneDrive\ReaperToolkit\library\` holds the stats cache, review CSVs and job state.
  It holds no audio.

## Your library (7,554 liked tracks)
| # | Family | Tracks | Eligible | Picks | Artists in picks | Years |
|---|---|---|---|---|---|---|
| 1 | Prog metal & djent | 720 | 690 | 25 | 25 | 2005–2026 |
| 2 | Metalcore, deathcore & heavy | 700 | 643 | 25 | 25 | 2000–2026 |
| 3 | Rock, prog & math rock | 544 | 513 | 25 | 25 | 1966–2024 |
| 4 | Emo, post-hardcore, punk & shoegaze | 568 | 524 | 25 | 25 | 1999–2026 |
| 5 | Hip hop & jazz rap | 1384 | 1307 | 25 | 25 | 1999–2026 |
| 6 | Trap, drill, rage & horrorcore | 745 | 673 | 25 | 25 | 2017–2026 |
| 7 | Hyperpop & electronic | 512 | 484 | 25 | 25 | 2011–2026 |
| 8 | Jazz, soul, funk & R&B | 301 | 289 | 25 | 25 | 1958–2026 |

Not in any family: 2,047 tracks have no genre tags, and 33 have only tags I didn't map. The untagged
tracks have suggested families, which you confirm in `untagged_review.csv`:

| Method | Tracks | How well it reproduces families on tagged tracks |
|---|---|---|
| Artist | 1,282 | not measured |
| Record label | 145 | 80% |
| Audio-feature nearest match | 653 | 46%, so weak; treat those as guesses |

## Tests: `scripts/test-step2.ps1 -Hardware` gives 155 passed (132 from Step 1 + 23 new) and the hardware check passes
| Requirement | Result |
|---|---|
| Coverage report with a reliability flag below 15 tracks | 25 and 15 tracks are `ok`, 14 and 3 are `LOW`, 0 is `none`. The family profile also carries `low`. |
| Rebuild from cache gives identical JSON | Byte-identical across the same process, reversed input order, and a fresh process |
| File vs loopback agreement (real WASAPI capture, local test player, -60 dB) | Calibration flat at 0.000 dB on all 3 tones, residual -235 dB (bit-exact). Integrated 0.00008 LU, LRA 0, true peak 0, worst band 0.03 dB, width 0.004 |
| Trimming 2 s at each end | Analyzed length is exact (simulated 14 s track gives 10.000 s) |
| Skip on ad, track change, buffering, missing audio, overflow, dropout silence | Each is rejected with a reason; failed tracks are retried on later runs |
| Resumable | A run killed mid-job continues where it stopped and does not redo cached tracks |
| Audio stays in RAM only | Any file write during capture fails the test; none happened. Output arrays are at most 70 long (stats only). The workspace holds only JSON under 64 KB |
| Picks | Deterministic. No live tracks. At most 2 per artist (actually 25 artists in each family). No loudness outliers |
| One-off profiles and local-file matching | Pass: matches by ISRC tag, or by "Artist - Title" with "(feat. …)" stripped |

## Not verified / caveats
- **Spotify itself has not been exercised.** It needs your developer app Client ID and a login
  (`docs/step2-spotify-setup.md`). The Spotify-vs-file comparison (`agree`) needs a track you own as a
  file, and `C:\Users\aidan\Music` is empty. The capture path is verified; Spotify's codec and its API
  timing are not.
- **Your Spotify prefs right now:** normalization looks on (the key is absent and Spotify's default is
  on), and `audio.equalizer_v2=true` suggests the EQ is on. My reading of those key meanings comes from
  observed prefs files, not Spotify documentation. Quality enumeration is 5; my guess is that means the
  top setting.
- The endpoint list is from Spotify's February 2026 changelog. Playback control
  (`/me/player/play|pause|volume|shuffle|repeat`) is still listed there.
- Nothing has been analyzed yet. The picks are waiting for your approval.
