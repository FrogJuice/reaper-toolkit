"""Streaming analysis core v1 (Python). Implements shared/spec/analysis-core-v1.md.

Feed float blocks shaped (channels, n) in any sizes; call .stats() at any time.
Audio is never retained beyond one FFT frame (+16 samples of true-peak history).
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np
from scipy.signal import sosfilt

CORE_VERSION = 1
BAND_K = list(range(-34, 27))
BAND_CENTERS = [1000.0 * 2.0 ** (k / 6.0) for k in BAND_K]
PERCENTILES = (5, 10, 25, 50, 75, 90, 95)

# ---------------------------------------------------------------- K-weighting
def kweight_sos(fs: float) -> np.ndarray:
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = math.tan(math.pi * f0 / fs)
    Vh = 10.0 ** (G / 20.0)
    Vb = Vh ** 0.4996667741545416
    a0 = 1.0 + K / Q + K * K
    shelf = [(Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0,
             1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0]
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = math.tan(math.pi * f0 / fs)
    d = 1.0 + K / Q + K * K
    hp = [1.0, -2.0, 1.0, 1.0, 2.0 * (K * K - 1.0) / d, (1.0 - K / Q + K * K) / d]
    return np.array([shelf, hp], dtype=np.float64)


# ---------------------------------------------------------------- histograms
class _LoudHist:
    LO, STEP, NB = -70.0, 0.01, 8000

    def __init__(self):
        self.count = np.zeros(self.NB, dtype=np.int64)
        self.sumz = np.zeros(self.NB, dtype=np.float64)
        self.max_l = -math.inf

    def add(self, z: float):
        if z <= 0.0:
            return
        L = -0.691 + 10.0 * math.log10(z)
        if not L > self.LO:
            return
        i = min(int(math.floor((L - self.LO) / self.STEP)), self.NB - 1)
        self.count[i] += 1
        self.sumz[i] += z
        self.max_l = max(self.max_l, L)

    def centres(self) -> np.ndarray:
        return self.LO + (np.arange(self.NB) + 0.5) * self.STEP

    def percentile(self, p: float, keep: np.ndarray | None = None):
        c = self.count if keep is None else np.where(keep, self.count, 0)
        n = int(c.sum())
        if n == 0:
            return None
        k = max(1, math.ceil(p / 100.0 * n))
        i = int(np.searchsorted(np.cumsum(c), k))
        return float(self.LO + (i + 0.5) * self.STEP)


def _lufs(z: float):
    return -0.691 + 10.0 * math.log10(z) if z > 0 else None


def _db10(x: float):
    return 10.0 * math.log10(x) if x > 0 else None


def _db20(x: float):
    return 20.0 * math.log10(x) if x > 0 else None


# ---------------------------------------------------------------- true peak
TP_TAPS_PER_PHASE = 24


def truepeak_taps() -> np.ndarray:
    """96-tap prototype centred on n=48, shape (4 phases, 24 taps)."""
    n = np.arange(96, dtype=np.float64)
    beta = 6.0
    u = (n - 48.0) / 48.0
    kais = np.i0(beta * np.sqrt(np.maximum(0.0, 1.0 - u * u))) / np.i0(beta)
    h = np.sinc((n - 48.0) / 4.0) * kais
    h *= 4.0 / h.sum()
    return np.stack([h[p::4] for p in range(4)])  # phase p uses h[p + 4j]


# ---------------------------------------------------------------- spectrum
def fft_size(fs: float) -> int:
    return 1 << math.ceil(math.log2(fs / 2.0))


def band_weights(fs: float, N: int) -> np.ndarray:
    df = fs / N
    nb = N // 2 + 1
    lo_bin = (np.arange(nb) - 0.5) * df
    hi_bin = (np.arange(nb) + 0.5) * df
    W = np.zeros((len(BAND_CENTERS), nb))
    for b, fc in enumerate(BAND_CENTERS):
        flo, fhi = fc * 2.0 ** (-1.0 / 12.0), fc * 2.0 ** (1.0 / 12.0)
        ov = np.minimum(hi_bin, fhi) - np.maximum(lo_bin, flo)
        W[b] = np.clip(ov, 0.0, None) / df
    return W


class StreamingAnalyzer:
    def __init__(self, fs: float, channels: int):
        if channels not in (1, 2):
            raise ValueError("channels must be 1 or 2")
        self.fs, self.C = float(fs), channels
        # loudness
        self.sos = kweight_sos(fs)
        self.zi = np.zeros((channels, self.sos.shape[0], 2))
        self.S = int(round(0.1 * fs))
        self.sub_acc = 0.0           # weighted (sum over channels) energy of current sub-block
        self.sub_pos = 0
        self.subs: deque[float] = deque(maxlen=30)
        self.hm, self.hs = _LoudHist(), _LoudHist()
        # peaks
        self.samples = 0
        self.sum_sq = 0.0
        self.peak = 0.0
        self.taps = truepeak_taps()
        self.tp_hist = np.zeros((channels, TP_TAPS_PER_PHASE - 1))
        self.tp = 0.0
        # spectrum
        self.N = fft_size(fs)
        self.H = self.N // 2
        n = np.arange(self.N)
        self.win = 0.5 - 0.5 * np.cos(2.0 * np.pi * n / self.N)
        c = np.full(self.N // 2 + 1, 2.0 / (self.N * np.sum(self.win ** 2)))
        c[0] = c[-1] = 1.0 / (self.N * np.sum(self.win ** 2))
        self.pscale = c
        self.W = band_weights(fs, self.N)
        self.buf = np.zeros((channels, 0))
        nbands = len(BAND_CENTERS)
        self.frames = 0
        self.sumM = np.zeros(nbands)
        self.sumS = np.zeros(nbands)
        self.wmean = np.zeros(nbands)
        self.wm2 = np.zeros(nbands)

    # ------------------------------------------------------------ feeding
    def process(self, block: np.ndarray):
        x = np.asarray(block, dtype=np.float64)
        if x.ndim == 1:
            x = x[np.newaxis, :]
        if x.shape[0] != self.C:
            raise ValueError("channel count mismatch")
        n = x.shape[1]
        if n == 0:
            return
        self.samples += n
        self.sum_sq += float(np.sum(x * x))
        self.peak = max(self.peak, float(np.max(np.abs(x))))
        self._loudness(x)
        self._truepeak(x)
        self._spectrum(x)

    def _loudness(self, x):
        y = np.empty_like(x)
        for ch in range(self.C):
            y[ch], self.zi[ch] = sosfilt(self.sos, x[ch], zi=self.zi[ch])
        e = np.sum(y * y, axis=0)  # channel weights all 1.0
        off, n = 0, e.shape[0]
        while off < n:
            m = min(self.S - self.sub_pos, n - off)
            self.sub_acc += float(np.sum(e[off:off + m]))
            self.sub_pos += m
            off += m
            if self.sub_pos == self.S:
                self.subs.append(self.sub_acc)
                self.sub_acc, self.sub_pos = 0.0, 0
                if len(self.subs) >= 4:
                    s4 = self.subs[-1] + self.subs[-2] + self.subs[-3] + self.subs[-4]
                    self.hm.add(s4 / (4 * self.S))
                if len(self.subs) == 30:
                    self.hs.add(sum(self.subs) / (30 * self.S))

    def _truepeak(self, x):
        xx = np.concatenate([self.tp_hist, x], axis=1)
        for ch in range(self.C):
            for p in range(4):
                y = np.convolve(xx[ch], self.taps[p], mode="valid")
                self.tp = max(self.tp, float(np.max(np.abs(y))))
        self.tp_hist = xx[:, -(TP_TAPS_PER_PHASE - 1):]

    def _spectrum(self, x):
        self.buf = np.concatenate([self.buf, x], axis=1)
        while self.buf.shape[1] >= self.N:
            fr = self.buf[:, :self.N]
            self._frame(fr)
            self.buf = self.buf[:, self.H:]

    def _frame(self, fr):
        if float(np.sum(fr * fr)) / (self.N * self.C) < 1e-7:
            return
        if self.C == 2:
            M, S = 0.5 * (fr[0] + fr[1]), 0.5 * (fr[0] - fr[1])
        else:
            M, S = fr[0], None
        PM = np.abs(np.fft.rfft(M * self.win)) ** 2 * self.pscale
        bM = self.W @ PM
        if S is not None:
            PS = np.abs(np.fft.rfft(S * self.win)) ** 2 * self.pscale
            bS = self.W @ PS
        else:
            bS = np.zeros_like(bM)
        self.frames += 1
        self.sumM += bM
        self.sumS += bS
        lvl = 10.0 * np.log10(bM + bS + 1e-30)
        d = lvl - self.wmean
        self.wmean += d / self.frames
        self.wm2 += d * (lvl - self.wmean)

    # ------------------------------------------------------------ results
    def stats(self, source: dict | None = None) -> dict:
        hm, hs = self.hm, self.hs
        integrated = None
        if hm.count.sum() > 0:
            zabs = hm.sumz.sum() / hm.count.sum()
            gate = -0.691 + 10.0 * math.log10(zabs) - 10.0
            keep = hm.centres() > gate
            if hm.count[keep].sum() > 0:
                integrated = _lufs(hm.sumz[keep].sum() / hm.count[keep].sum())
        lra = None
        if hs.count.sum() > 0:
            gate = -0.691 + 10.0 * math.log10(hs.sumz.sum() / hs.count.sum()) - 20.0
            keep = hs.centres() > gate
            p10, p95 = hs.percentile(10, keep), hs.percentile(95, keep)
            if p10 is not None:
                lra = p95 - p10
        pct = {f"p{p}": hs.percentile(p) for p in PERCENTILES}
        hist = np.zeros(70, dtype=np.int64)
        if hs.count.sum() > 0:
            lu_bin = np.minimum((np.arange(hs.NB) // 100), 69)  # 100 x 0.01 LU per 1-LU bin
            np.add.at(hist, lu_bin, hs.count)

        peak_db = _db20(self.peak)
        rms_db = _db10(self.sum_sq / (self.samples * self.C)) if self.samples else None
        tp_db = _db20(max(self.tp, self.peak))
        crest = (peak_db - rms_db) if (peak_db is not None and rms_db is not None) else None
        plr = (tp_db - integrated) if (tp_db is not None and integrated is not None) else None

        power, std, width = [], [], []
        for b in range(len(BAND_CENTERS)):
            tot = self.sumM[b] + self.sumS[b]
            if self.frames == 0 or tot / self.frames < 1e-20:
                power.append(None); width.append(None); std.append(None)
            else:
                power.append(10.0 * math.log10(tot / self.frames))
                width.append(float(self.sumS[b] / tot))
                std.append(float(math.sqrt(max(0.0, self.wm2[b] / self.frames))))
        nyq95 = 0.95 * self.fs / 2.0
        available = [fc * 2.0 ** (1.0 / 12.0) <= nyq95 for fc in BAND_CENTERS]

        return {
            "format": "tk.track_stats", "version": 1,
            "analyzer": {"impl": "python", "core_version": CORE_VERSION},
            "source": source or {"kind": "file"},
            "sample_rate": self.fs, "channels": self.C, "samples": self.samples,
            "loudness": {
                "integrated_lufs": integrated, "lra_lu": lra,
                "max_momentary_lufs": hm.max_l if hm.count.sum() else None,
                "max_short_term_lufs": hs.max_l if hs.count.sum() else None,
                "short_term_percentiles": pct,
                "short_term_histogram": {"lo": -70, "step": 1, "counts": [int(v) for v in hist]},
            },
            "peak": {"sample_peak_dbfs": peak_db, "true_peak_dbtp": tp_db, "rms_dbfs": rms_db,
                     "crest_db": crest, "plr_db": plr},
            "spectrum": {"band_centers_hz": BAND_CENTERS, "power_db": power, "std_db": std,
                         "width": width, "available": available, "frames": self.frames},
        }


def analyze_file(path: str, block: int = 65536, source: dict | None = None) -> dict:
    """Stream a file from disk through the analyzer (never loads it whole)."""
    import soundfile as sf
    with sf.SoundFile(path) as f:
        if f.channels > 2:
            raise ValueError("only mono/stereo supported in core v1")
        an = StreamingAnalyzer(f.samplerate, f.channels)
        for blk in f.blocks(blocksize=block, dtype="float64", always_2d=True):
            an.process(blk.T)
    return an.stats(source or {"kind": "file", "path": str(path)})
