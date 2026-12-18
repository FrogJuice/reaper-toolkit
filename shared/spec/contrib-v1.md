# CONTRIB v1 (JSFX): shared memory layout `TK_CONTRIB`

Source: `jsfx/`.
- `tk_contrib_send.jsfx`: one per track or bus.
- `tk_contrib_view.jsfx`: usually on the master.
- `tk_contrib_names.lua`: optional, publishes track names.

All instances in one REAPER session share `options:gmem=TK_CONTRIB`, which holds 8M doubles. The space is
per process and starts zeroed. Nothing is written to disk and nothing goes over the network.

## Analysis (send)
- **Window:** stereo, Hann, N = 16384 (32768 above 64 kHz), hop N/2. Bins are 2.9 Hz wide at 48 kHz.
- **FFT:** one complex FFT with L as the real part and R as the imaginary part.
  `|XL|² + |XR|² = (|Z_k|² + |Z_{N−k}|²) / 2`.
- **Bands:** 31 1/3-octave bands, centres `1000·2^((b−17)/3)` Hz (b = 0..30, 19.7 Hz to 19.95 kHz),
  edges at centre·2^(±1/6). Bins split between bands by fractional overlap.
- **Value:** mean square per channel, averaged over L and R. A full-scale sine reads 0.5.
- **Averaging** (set by the view):
  - Live: exponential, τ = 1 s.
  - Long-term: running mean over every frame analysed while the transport is playing or recording
    (render counts as playing). Silent frames count.
- The tables are rebuilt whenever `srate` changes. This is checked in `@block` as well as `@init`.

## Layout (gmem indices)
| Range | Content |
|---|---|
| 0 | format version = 1 |
| 1 / 2 / 3 | slot count (128) / band count (31) / slot stride (128) |
| 4 | averaging mode: 0 live, 1 long-term. Written by the view. |
| 5 | reset generation. The view's Reset increments it; sends clear their averages when it changes. |
| 6 | instance id counter (`atomic_add`). Each send takes a unique id. |
| 7 | names table base (= 16448) |
| 64 + s·128 | slot s (s = 0..127), see below |
| 16448 + e·33 | names table entry e = track index + 1 (0 = master): [length, 32 ASCII codes] |
| 50240 + … | view summary: [0] block counter, [1] gfx frame counter, [2] active slots, then per band b: [10+3b] total power, [11+3b] top slot, [12+3b] top share |

Slot fields:
| Offset | Field |
|---|---|
| +0 | owner id (0 = free). Claimed with `atomic_setifequal(owner, 0, id)`. |
| +1 | heartbeat: frame counter. Written last, so a reader sees a complete frame once it changes. |
| +2 / +3 | track index from `get_host_placement` (−1 = master) / position in the FX chain |
| +4 / +5 | sample rate / seconds averaged |
| +6 | total power (sum of bands) |
| +7, +8..+39 | label length, label ASCII codes (typed into the send window) |
| +40..+70 | band power, b = 0..30 |

## Slot ownership
- A send prefers slot `track + 1` and probes upward if that slot is taken.
- It re-checks ownership on every block and re-claims a slot if it lost it.
- The view frees a slot whose heartbeat hasn't moved for 3 s, but only while some other slot is still
  moving. This way, removed or disabled sends disappear, while stopping the transport freezes the chart
  instead of emptying it.
- Turning a send's **Publish** off releases its slot at once.

## Names
REAPER 7.84 JSFX can't read their track's name: `get_host_placement` accepts a third string argument
but always returned an empty string in testing. The view uses the first available of:
1. the label typed in the send window;
2. the names table, filled by `tk_contrib_names.lua` while it runs;
3. "Track N" or "Master".

A second send on the same track is shown as "Name (2)".

## Shares and double counting
- A band's share for a send is its power divided by the sum over all live sends. Correlation between
  tracks is ignored, which is the usual energy attribution.
- Put sends on the sources you want compared. If a send sits on a track **and** on the bus that track
  feeds, that audio is counted twice.

## EEL2 pitfalls (found while testing; keep in mind when editing the JSFX)
- Names are case-insensitive: a local `acc` is the same as a buffer `ACC`. Never name a local like a
  global buffer.
- No `1e-12` style literals. Writing one is a parse error that silently disables the `@init` functions.
  Write decimals.
- `@init` doesn't always rerun on a sample-rate change, so check `srate` in `@block`.
