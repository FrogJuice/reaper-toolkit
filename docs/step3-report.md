# Step 3 report: MASTER v1 (2026-11-20)

## What exists
- **TK Master VST3** (`plugins/master/`), installed to `%LOCALAPPDATA%\Programs\Common\VST3`.
  - Profile matching: EQ, per-band mid/side width, loudness, and a true-peak limiter.
  - Workflow: Learn, then Apply, then Refine.
  - A/B bypass plus a Level-match switch.
  - The window shows the mid and side EQ curves.
  - The match is saved with the project.
  - Spec: `shared/spec/master-v1.md`.
- **`tk_master_render.exe`:** runs the same engine offline over a WAV and writes a JSON report.
- **Tests:**
  - `glue/tests/test_master.py`.
  - `scripts/run-pluginval.ps1`.
  - `scripts/test-step3-demo.ps1`: REAPER on a hidden desktop.
  - `scripts/test-step3.ps1` runs all of them.
- **pluginval 1.0.4:** the official Tracktion release from GitHub (`pluginval_Windows.zip`, 2,408,590 bytes,
  SHA-256 C08E61CE…C715AB), unpacked in `third_party/tools`. The binary is unsigned. Nothing was installed
  system-wide.

## Results: `scripts/test-step3.ps1` gives 162 pytest passed, pluginval SUCCESS, demo pass
| Requirement | Result |
|---|---|
| pluginval strictness ≥ 5 | Strictness **10** passes, with no warnings in the log. Editor tests ran on the hidden desktop. |
| Spectral error drop | 5.04 dB → **0.21 dB** (48 kHz); 3.92 dB → 0.21 dB (44.1 kHz) |
| Limiter ceiling within 0.1 dBTP | Ceiling -1 gives **-1.030**, ceiling -0.3 gives -0.562, ceiling -2 gives -2.030. Measured with the shared BS.1770 meter, and checked again in Python. |
| A/B match within 0.5 LU | Bypass equals the input exactly. Level-matched processed vs bypass differs by **< 0.0001 LU** offline and 0.0015 LU in REAPER. |
| Output loudness vs profile target | After Refine: **within 0.0001 LU** at 48 kHz, within 0.1 LU at the other settings. |
| Width error | 0.147 → 0.096 (48 kHz) and 0.130 → 0.062 (44.1 kHz). This is a partial reduction by design: bass is never widened, and the change is capped at ±6 dB per band. |
| Latency compensation | With EQ, width and gain off, the output equals the input to -136.5 dB (sample-exact). REAPER's render lines up with the offline render at offset 0. |
| Demo render in REAPER | Learn, Apply and Refine were driven by script. Result: -14.18 LUFS (target -14.22), -1.03 dBTP, latency 4204 samples. Files are in `build/step3/demo/`. |
| Unreachable target (a profile louder than the mix can get) | The ceiling still holds (-1.03 dBTP). The report says the target was not reached (-7.8 vs -4.0 LUFS). |

## Not verified / caveats
- **All test audio is synthetic.** It is shaped noise with pulses, and the references are tanh-clipped
  noise. I haven't judged how it sounds on real music, and there are no real profiles yet: none of your
  liked tracks have been analyzed.
- **Unreachable targets:** if a profile is louder than the mix can reach at the ceiling, the limiter
  holds the ceiling and the output stays quieter than the target. The plugin can't do better without
  heavier processing.
- **Refine needs a second playback.** Learn is also on the input. Matching only knows what was played
  during Learn.
- **Stereo only.** The match EQ adds 85 ms of latency at 48 kHz, which REAPER compensates for.
- **One run used a 44.1 kHz project rendered to 48 kHz.** REAPER's resampling after the limiter put the
  true peak at -0.988 dBTP. That is still within 0.1 dB of the ceiling but above it. The demo now pins
  the project to 48 kHz.
