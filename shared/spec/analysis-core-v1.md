# Analysis core v1: the algorithm spec shared by C++ and Python

Both implementations (`plugins/common/analysis/`, `glue/tk_glue/analysis/`) follow this spec
exactly, so they agree to floating-point noise. They are **streaming** analyzers: you feed blocks
of any size and read stats at any time. They never hold the audio. Memory use is O(FFT size +
fixed histograms), whatever the file length.

Input: 1 or 2 channels of float samples (full scale = 1.0) at sample rate `fs` (32–192 kHz).
With mono input the side channel is zero.

## 1. Loudness (ITU-R BS.1770-4 / EBU R128)
**K-weighting.** Two cascaded biquads per channel. Coefficients are derived for any `fs` with
the libebur128 formulas below; at 48 kHz they reproduce the BS.1770 table.
- Shelf: `f0=1681.974450955533, G=3.999843853973347 dB, Q=0.7071752369554196`.
  `K=tan(pi*f0/fs), Vh=10^(G/20), Vb=Vh^0.4996667741545416, a0=1+K/Q+K^2`.
  `b=[(Vh+Vb*K/Q+K^2)/a0, 2(K^2-Vh)/a0, (Vh-Vb*K/Q+K^2)/a0]`, `a=[1, 2(K^2-1)/a0, (1-K/Q+K^2)/a0]`.
- High-pass: `f0=38.13547087602444, Q=0.5003270373238773, K=tan(pi*f0/fs), d=1+K/Q+K^2`.
  `b=[1,-2,1]`, `a=[1, 2(K^2-1)/d, (1-K/Q+K^2)/d]`.
- Direct form I or II transposed (both give the same output). Computed in double precision.

**Sub-blocks.** `S = round(0.1*fs)` samples. For each finished sub-block, store the per-channel
sum of squared K-weighted samples. Channel weights are 1.0 (L, R or mono).
- Momentary `z_m` = Σch(sum of the last 4 sub-blocks)/(4S), available from sub-block 4 onward.
- Short-term `z_s` = Σch(sum of the last 30 sub-blocks)/(30S), available from sub-block 30 onward.
- Loudness `L = -0.691 + 10*log10(z)`. A trailing partial sub-block is ignored.

**Histograms (bounded memory).** Bins are 0.01 LU wide over [-70, +10) LUFS: 8000 bins, each
holding `count` and `sum_z`. Values above +10 are put in the top bin. Values ≤ -70 are dropped
(absolute gate). Each momentary block goes into the M histogram and each short-term block into
the ST histogram.

**Integrated (I).** `Zabs` = Σsum_z/Σcount over all M bins. `Γr = -0.691+10log10(Zabs) - 10`.
I = `-0.691+10log10(Σsum_z/Σcount)` over the M bins whose **centre** > Γr. If no blocks pass
the gate, I = -inf, written as `null`.

**Loudness range (LRA, EBU Tech 3342).** Uses the ST histogram. `Γr` = -0.691+10log10(mean
z_s over all bins) - 20. The kept bins have centre > Γr. LRA = P95 − P10 of the kept values.

**Percentile (nearest rank on the histogram).** For n values and p in [0,100]: `k =
max(1, ceil(p/100*n))`. The result is the centre of the bin that holds the k-th smallest value.

**Short-term distribution.** Uses the ST histogram (absolute gate only). Reports the 5, 10,
25, 50, 75, 90 and 95 percentiles, `max_short_term` and `max_momentary` (the exact maxima of
the values above -70), and a 1-LU histogram of counts over [-70, 0) (70 bins, values ≥ 0 go in the last bin).

## 2. Peaks and crest
- `sample_peak` = max |x| over all channels.
- `rms_db` = 10log10(Σx²/(N·C)).
- `crest_db` = 20log10(sample_peak) - rms_db.
- `plr_db` = true_peak_dbtp - integrated_lufs.

## 3. True peak (4× oversampled)
Polyphase interpolator, L=4 phases × T=24 taps = 96-tap prototype centred on an integer tap,
so phase 0 reproduces the input samples exactly (delayed by 12):
`h[n] = sinc((n-48)/4) * I0(6*sqrt(1-((n-48)/48)^2)) / I0(6)`, n=0..95, normalised so Σh = 4.
`sinc(x)=sin(pi x)/(pi x)`, sinc(0)=1. Response: ±0.002 dB to 20 kHz at 48 kHz; stopband ≤ -62 dB.
Phase p (0..3) uses taps `h[p + 4j]`, j=0..23, on the 24 most recent input samples
(`y_p[t] = Σ_j h[p+4j] * x[t-j]`). `true_peak` = max(sample_peak, max |y| over all phases and
channels). Reported as dBTP = 20log10(true_peak). History starts at zero.

## 4. 1/6-octave long-term spectrum and per-band width
- Bands: centres `fc_k = 1000*2^(k/6)`, k = -34..26 (19.7 Hz to 20.2 kHz, 61 bands).
  Edges `fc*2^(±1/12)`.
- Frames: `N = 2^ceil(log2(fs/2))` (32768 at 44.1/48 kHz), hop N/2, periodic Hann
  `w[n]=0.5-0.5cos(2πn/N)`. Only complete frames count. Frame k covers samples [kN/2, kN/2+N).
- Frame gate: skip the frame if its un-windowed mean square over all channels is < 1e-7 (-70 dBFS).
- M=(L+R)/2 and S=(L-R)/2 (mono: M=x, S=0). FFT each and form bin powers
  `P = |X|² * c`, with `c = 2/(N*Σw²)` for 0<i<N/2 and `1/(N*Σw²)` at DC and Nyquist.
  Σ_i(P_M+P_S) is then about the frame's mean square per channel.
- Band power: `Σ_i wgt(i,b) * P_i`. `wgt` is the overlap of bin interval [(i-0.5)Δf, (i+0.5)Δf]
  with the band, divided by Δf (Δf = fs/N).
- Accumulated over kept frames, per band: ΣP_M, ΣP_S, and a Welford mean/variance of the frame
  band level `10log10(P_M+P_S+1e-30)`.
- Output per band:
  - `power_db = 10log10((ΣP_M+ΣP_S)/frames)`: dBFS, where a full-scale sine (both channels) reads
    -3.01 dB.
  - `std_db`: within-track spread over time.
  - `width = ΣP_S/(ΣP_M+ΣP_S)`: 0 = mono, 0.5 = uncorrelated, 1 = polarity-inverted.
  - `available`: false when the band's upper edge exceeds 0.95*fs/2.
- A band whose mean power is < 1e-20 (-200 dBFS), or with no kept frames, reports `power_db`,
  `std_db` and `width` as `null`. This avoids comparing float rounding residue.
- `std_db` is the population standard deviation, `sqrt(M2/frames)`.

## Tolerances between implementations (tested)
I, short-term percentiles, LRA ≤ 0.01 LU. True peak ≤ 0.01 dB. Band power ≤ 0.01 dB.
Width ≤ 1e-4.
