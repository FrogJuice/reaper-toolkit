# MASTER v1 (TK Master VST3)

This is an independent implementation of the Matchering approach. No Matchering code is used.
Source: `plugins/master/`. The VST3 and the offline tool `tk_master_render` share `MasterEngine`.

## Signal chain
```
in ─┬─> M/S ─> mid FIR ┐                                      ┌─> out
    │          side FIR ┴─> L/R ─> gain ─> true-peak limiter ─┤   (level-match: × comp ≤ 1)
    └─> delay (= total latency) ──────────────── A/B bypass ──┘
```

**Match EQ:**
- Linear phase, length `2^ceil(log2(0.17·fs))`: 8192 taps at 44.1 or 48 kHz.
- Designed by frequency sampling of the 61-band curve, interpolated over log frequency.
- Hann window. Delay is N/2.

**Limiter:**
- Stereo-linked, 2 ms lookahead.
- Peak detection is 4× oversampled with the shared 96-tap BS.1770 interpolator; peaks on both sides of
  each sample count.
- Gain path: sliding minimum, then 80 ms release, then a box average over the lookahead.
- Every output sample is attenuated at least as much as its own peak requires.
- Aims 0.03 dB under the ceiling.

**Latency:** N/2 + lookahead + 12 samples. That is 4204 samples at 48 kHz. It is reported to the host.

## Match computation (from input `tk.track_stats` and a `tk.profile`)
**EQ**, per band:
- `d = (profile.rel_db_mean − (power_db − integrated)) × confidence`.
- Bands with no data take the nearest valid value.
- Smoothed twice with [¼ ½ ¼] (about 1/3 octave), scaled by EQ amount, clamped to ±12 dB.

**Width**, per band:
- The new side ratio is `w' = w + width_amount · confidence · (w_profile − w)`.
- Below 120 Hz, `w'` can never exceed `w`, so bass is never widened.
- Mid gain `10·log10((1−w')/(1−w))` and side gain `10·log10(w'/w)` keep the band's total power.
- Both are clamped to ±6 dB and smoothed once.

**Gain:**
- `target − input integrated − predicted EQ loudness change`.
- The predicted change is the K-weighted band-power sum before and after the EQ.

**Refine:** measures the processed output and adds `target − measured` as a trim. This absorbs the
limiter's loudness loss.

## Plugin workflow and parameters
1. Choose a **Profile #**. The list is the `*.profile.json` files in the profiles folder, sorted by name.
2. Turn **Learn input** on, play the song, then turn it off.
3. Press **Apply match**.
4. Turn **Refine loudness** on, play the song again, then turn it off.

Other controls:
- **EQ amount** and **Width amount** re-match automatically.
- **Ceiling** (dBTP) and **Output trim**.
- **A/B bypass:** the delay-compensated original at its own level.
- **Level-match for A/B:** turns the processed signal down to the original's loudness. It never raises
  either side.
- **Status:** 0 idle, 1 learned, 2 matched, 3 refined. It is read-only in practice and lets scripts
  follow progress.

**State:** the match curves, gains and refine trim are saved with the project. Reopening the project
needs no relearn.

**Threads:**
- The audio thread runs only the engine and, while learning or refining, the allocation-free analyzer.
- Profile I/O, statistics, matching and FIR design run on the message thread (20 Hz timer).
- JUCE's Convolution swaps in new impulse responses without blocking.

## v1.1: dynamics match and colour

New signal chain:
```
in -> M/S -> match EQ -> L/R -> dynamics match -> gain -> glue -> [4x oversampled: saturation -> exciter] -> limiter -> out
```

**Dynamics match** (parameter **Dynamics match**, 0–100 %, default 100):
- Uses the short-term loudness spread `S = p95 − p10`. Inputs come from the learned stats; the profile values are means of the relative percentiles.
- **Threshold:** the input's p50, shifted by the match EQ's predicted loudness change.
- **Ratio:**
  - A ratio `R` above p50 gives a new spread of `(p50 − p10) + (p95 − p50)/R`. `R` is solved so that this equals the profile's spread.
  - `R` is limited to 1–4, then scaled: `1 + amount·(R − 1)`.
  - The stage is off (`R = 1`) when the input spread is within 0.5 LU of the profile's, or smaller.
- **Detector:** K-weighted (BS.1770) mean square summed over both channels, with a 200 ms time constant. The levels are LUFS-like.
- **Gain smoothing:** 20 ms attack, 250 ms release. Soft knee 6 dB. Stereo-linked, no lookahead.
- **Gain:** the input's 1-LU short-term histogram predicts the loudness the stage removes, and the match gain adds it back. Refine measures the rest.

**Glue** (parameter **Glue**, 0–100 %, default 0):
- A 2:1 soft-knee (6 dB) compressor after the gain.
- Threshold: `target + trim + 4 − 8·amount` LUFS.
- Same K-weighted detector, but 5 ms, with 30 ms attack and 200 ms release.
- Makeup gain is predicted from the histogram.

**Saturation** (parameter **Saturation**, 0–100 %, default 0):
- Curve: `y = (tanh(k·x + 0.2) − tanh 0.2) / (k·(1 − tanh² 0.2))`, which keeps the small-signal gain at 1.
- Drive `k` goes up to +18 dB. The effect fades in over the first quarter of the knob.
- A 10 Hz DC blocker follows, needed because the asymmetric curve produces DC.

**Exciter** (parameters **Excite**, 0–100 %, default 0, and **Excite from**, 1–12 kHz, default 5 kHz):
- Takes the band above **Excite from** (2nd-order Butterworth high-pass).
- Full-wave rectifies it, which creates even harmonics independent of level.
- High-passes the result again at the same frequency and adds it, scaled by the amount.

**Oversampling:** saturation and the exciter run inside a 4× polyphase FIR half-band oversampler. Its latency is integer and always reported.
- When both amounts are 0, the delayed dry signal is used instead, bit-exact.
- Switching between the two paths crossfades over 20 ms.

**Compatibility:** the new parameters have version hint 2.
- The defaults reproduce v1's audio, delayed by the oversampler's latency (reported to the host). The exception is Dynamics match, which applies only after **Apply match**.
- States saved by v1 restore with the dynamics stage off until the next Apply.
