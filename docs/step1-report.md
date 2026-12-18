# Step 1 report: shared analysis core (2026-11-19)

## What exists
- **Formats (versioned, `shared/spec/`):**
  - `analysis-core-v1.md`: the exact algorithm both implementations follow.
  - `track_stats.v1.schema.json`: per-track stats, also the Step 2 stats cache. Holds no audio.
  - `profile.v1.schema.json`
  - `analysis.v1.schema.json`: the per-project flag sidecar.
  - Worked examples in `examples/`.
- **C++ core** (`plugins/common/analysis/`): no dependencies. `process()` never allocates.
  `tk_analyze.exe` is a CLI that streams WAV files.
- **Python core** (`glue/tk_glue/analysis/`): numpy/scipy, streaming via `soundfile.blocks`.
  `python -m tk_glue.analyze_cli file.wav` runs it from the command line.
- **Measurements:** BS.1770-4 integrated / momentary / short-term loudness, EBU 3342 LRA,
  short-term distribution (percentiles + 1-LU histogram), sample peak / RMS / crest / PLR,
  4× true peak, 61-band 1/6-octave long-term spectrum (with within-track std), and per-band
  stereo width.
- **Test vectors:** `shared/test_vectors/generate.py` builds 19 deterministic files (EBU 3341 #1-5
  and 3342 #1-4 synthesized from the published descriptions, true-peak cases, sines, pink noise at
  48 and 44.1 kHz, silence).

## Test results: `scripts/test-step1.ps1` gives 132 passed, 0 failed
| Comparison | Worst difference measured |
|---|---|
| C++ vs Python: integrated, LRA, short-term percentiles | 4e-14 LU (histograms identical) |
| C++ vs Python: true peak | 7e-15 dB |
| C++ vs Python: band power / band std / width | 4e-7 dB / 5e-7 dB / 5e-15 |
| vs libebur128 (reference meter, via pyebur128): integrated | < 0.0001 LU |
| vs libebur128: LRA | 0.008 LU |
| vs libebur128: true peak | 0.054 dB |
| vs pyloudnorm: integrated | ≤ 0.05 LU (test bound) |
| EBU 3341 synthesized (spec ±0.1 LU) | -22.98 to -23.00 LUFS, all pass |
| EBU 3342 synthesized (spec ±1 LU) | LRA 5, 10, 15, 20 measured exactly |
| Block-size invariance (C++ blocks of 1, 37, 4096, 65536; Python 37 to 65536) | identical |
| Memory: C++ over 1 h of stereo at 48 kHz | 6.0 MB peak working set, flat from 6 min to 60 min |
| Memory: Python 1 min vs 10 min | 5.8 MB vs 5.8 MB traced peak |

**Fix made during testing:** the first true-peak filter was centred half a tap off, so 12 kHz
crests read 0.17 dB low. The spec now uses a 96-tap filter centred on an integer tap. It is flat
to ±0.002 dB up to 20 kHz.

## Not verified / caveats
- **Official EBU test files were not used.** I synthesized the sine-sequence cases from their
  descriptions. The "authentic programme" and multichannel cases need the official EBU files.
- **True peak runs 0.10 dB above the ideal on `tp_12k_45deg`.** The tone starts abruptly, and
  the onset rings. libebur128 reads the same value (diff 0.0001 dB). It is within the EBU
  -0.4/+0.2 dB tolerance.
- **Mono and stereo only** (core v1). Surround channel weights are not implemented.
- **`computeStats()` is not real-time safe** (it allocates). MASTER will snapshot on the GUI
  thread in Step 3.
