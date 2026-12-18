#include "tk_analysis.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <numbers>

namespace tk::analysis
{
namespace
{
constexpr double kPi = std::numbers::pi;

double besselI0 (double x)
{
    double sum = 1.0, term = 1.0, q = x * x / 4.0;
    for (int k = 1; k < 500; ++k)
    {
        term *= q / ((double) k * (double) k);
        sum += term;
        if (term < sum * 1e-17) break;
    }
    return sum;
}

Opt lufs (double z) { return z > 0 ? Opt (-0.691 + 10.0 * std::log10 (z)) : std::nullopt; }
Opt db10 (double x) { return x > 0 ? Opt (10.0 * std::log10 (x)) : std::nullopt; }
Opt db20 (double x) { return x > 0 ? Opt (20.0 * std::log10 (x)) : std::nullopt; }
} // namespace

const std::array<double, kNumBands>& bandCenters()
{
    static const auto c = []
    {
        std::array<double, kNumBands> a {};
        for (int i = 0; i < kNumBands; ++i)
            a[(size_t) i] = 1000.0 * std::pow (2.0, (kBandKMin + i) / 6.0);
        return a;
    }();
    return c;
}

std::array<std::array<double, 24>, 4> truePeakTaps()
{
    std::array<double, 96> h {};
    const double beta = 6.0, i0b = besselI0 (beta);
    double sum = 0;
    for (int n = 0; n < 96; ++n)
    {
        const double x = (n - 48.0) / 4.0;
        const double sinc = x == 0.0 ? 1.0 : std::sin (kPi * x) / (kPi * x);
        const double u = (n - 48.0) / 48.0;
        h[(size_t) n] = sinc * besselI0 (beta * std::sqrt (std::max (0.0, 1.0 - u * u))) / i0b;
        sum += h[(size_t) n];
    }
    std::array<std::array<double, 24>, 4> taps {};
    for (int p = 0; p < 4; ++p)
        for (int j = 0; j < 24; ++j)
            taps[(size_t) p][(size_t) j] = h[(size_t) (p + 4 * j)] * 4.0 / sum;
    return taps;
}

// ------------------------------------------------------------------ histogram
LoudnessHistogram::LoudnessHistogram() : count ((size_t) kBins, 0), sumz ((size_t) kBins, 0.0) {}

void LoudnessHistogram::add (double z) noexcept
{
    if (! (z > 0.0)) return;
    const double L = -0.691 + 10.0 * std::log10 (z);
    if (! (L > kLo)) return;
    const int i = std::min ((int) std::floor ((L - kLo) / kStep), kBins - 1);
    ++count[(size_t) i];
    sumz[(size_t) i] += z;
    ++total;
    maxL = std::max (maxL, L);
}

Opt LoudnessHistogram::percentile (double p, double gateCentreAbove) const
{
    int64_t n = 0;
    for (int i = 0; i < kBins; ++i)
        if (centre (i) > gateCentreAbove) n += count[(size_t) i];
    if (n == 0) return std::nullopt;
    const int64_t k = std::max<int64_t> (1, (int64_t) std::ceil (p / 100.0 * (double) n));
    int64_t cum = 0;
    for (int i = 0; i < kBins; ++i)
    {
        if (! (centre (i) > gateCentreAbove)) continue;
        cum += count[(size_t) i];
        if (cum >= k) return centre (i);
    }
    return std::nullopt;
}

// ------------------------------------------------------------------ analyzer
StreamingAnalyzer::StreamingAnalyzer (double sampleRate, int numChannels)
    : fs (sampleRate), C (std::clamp (numChannels, 1, 2))
{
    {   // K-weighting
        double f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
        double K = std::tan (kPi * f0 / fs), Vh = std::pow (10.0, G / 20.0), Vb = std::pow (Vh, 0.4996667741545416);
        double a0 = 1.0 + K / Q + K * K;
        kw[0] = { (Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0,
                  2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0 };
        f0 = 38.13547087602444; Q = 0.5003270373238773;
        K = std::tan (kPi * f0 / fs);
        const double d = 1.0 + K / Q + K * K;
        kw[1] = { 1.0, -2.0, 1.0, 2.0 * (K * K - 1.0) / d, (1.0 - K / Q + K * K) / d };
    }
    S = (int) std::lround (0.1 * fs);
    tpTaps = truePeakTaps();

    N = 1 << (int) std::ceil (std::log2 (fs / 2.0));
    H = N / 2;
    win.resize ((size_t) N);
    double sw2 = 0;
    for (int n = 0; n < N; ++n) { win[(size_t) n] = 0.5 - 0.5 * std::cos (2.0 * kPi * n / N); sw2 += win[(size_t) n] * win[(size_t) n]; }
    pscale.assign ((size_t) (N / 2 + 1), 2.0 / (N * sw2));
    pscale.front() = pscale.back() = 1.0 / (N * sw2);
    for (auto& b : buf) b.assign ((size_t) N, 0.0);
    fftBuf.resize ((size_t) N);
    twiddle.resize ((size_t) N / 2);
    for (int k = 0; k < N / 2; ++k) twiddle[(size_t) k] = std::polar (1.0, -2.0 * kPi * k / N);
    bitrev.resize ((size_t) N);
    const int bits = (int) std::log2 (N);
    for (int i = 0; i < N; ++i)
    {
        int r = 0;
        for (int b = 0; b < bits; ++b) if (i & (1 << b)) r |= 1 << (bits - 1 - b);
        bitrev[(size_t) i] = r;
    }
    const double df = fs / N;
    bandW.resize (kNumBands);
    for (int b = 0; b < kNumBands; ++b)
    {
        const double fc = bandCenters()[(size_t) b];
        const double flo = fc * std::pow (2.0, -1.0 / 12.0), fhi = fc * std::pow (2.0, 1.0 / 12.0);
        auto& bw = bandW[(size_t) b];
        bw.first = -1;
        for (int i = 0; i <= N / 2; ++i)
        {
            const double ov = std::min ((i + 0.5) * df, fhi) - std::max ((i - 0.5) * df, flo);
            if (ov > 0)
            {
                if (bw.first < 0) bw.first = i;
                bw.w.resize ((size_t) (i - bw.first + 1), 0.0);
                bw.w.back() = ov / df;
            }
        }
        if (bw.first < 0) bw.first = 0;
    }
    binPM.resize ((size_t) (N / 2 + 1));
    binPS.resize ((size_t) (N / 2 + 1));
    reset();
}

void StreamingAnalyzer::reset()
{
    for (auto& s : kwState) s.fill (0.0);
    subPos = 0; subAcc = 0; subCount = 0; subHead = 0; subs.fill (0.0);
    std::fill (hm.count.begin(), hm.count.end(), 0); std::fill (hm.sumz.begin(), hm.sumz.end(), 0.0);
    std::fill (hs.count.begin(), hs.count.end(), 0); std::fill (hs.sumz.begin(), hs.sumz.end(), 0.0);
    hm.maxL = hs.maxL = -1e300; hm.total = hs.total = 0;
    samples = 0; sumSq = 0; peak = 0; tp = 0;
    for (auto& h : tpHist) h.fill (0.0);
    tpPos = 0;
    fill = 0;
    frames = 0;
    sumM.fill (0); sumS.fill (0); wMean.fill (0); wM2.fill (0);
}

void StreamingAnalyzer::process (const float* const* x, int n) noexcept
{
    if (n <= 0) return;
    samples += n;
    for (int ch = 0; ch < C; ++ch)
        for (int i = 0; i < n; ++i)
        {
            const double v = x[ch][i];
            sumSq += v * v;
            peak = std::max (peak, std::abs (v));
        }
    processLoudness (x, n);
    processTruePeak (x, n);
    processSpectrum (x, n);
}

void StreamingAnalyzer::processLoudness (const float* const* x, int n) noexcept
{
    for (int i = 0; i < n; ++i)
    {
        double e = 0;
        for (int ch = 0; ch < C; ++ch)
        {
            double v = x[ch][i];
            auto& st = kwState[(size_t) ch];
            for (int s = 0; s < 2; ++s)
            {
                const auto& q = kw[(size_t) s];
                const double y = q.b0 * v + st[(size_t) (2 * s)];
                st[(size_t) (2 * s)] = q.b1 * v - q.a1 * y + st[(size_t) (2 * s + 1)];
                st[(size_t) (2 * s + 1)] = q.b2 * v - q.a2 * y;
                v = y;
            }
            e += v * v;
        }
        subAcc += e;
        if (++subPos == S)
        {
            subs[(size_t) subHead] = subAcc;
            subHead = (subHead + 1) % 30;
            subCount = std::min (subCount + 1, 30);
            subAcc = 0; subPos = 0;
            if (subCount >= 4)
            {
                double s4 = 0;
                for (int k = 1; k <= 4; ++k) s4 += subs[(size_t) ((subHead - k + 30) % 30)];
                hm.add (s4 / (4.0 * S));
            }
            if (subCount == 30)
            {
                double s30 = 0;
                for (int k = 1; k <= 30; ++k) s30 += subs[(size_t) ((subHead - k + 30) % 30)];
                hs.add (s30 / (30.0 * S));
            }
        }
    }
}

void StreamingAnalyzer::processTruePeak (const float* const* x, int n) noexcept
{
    for (int i = 0; i < n; ++i)
    {
        tpPos = (tpPos + 1) & 31;
        for (int ch = 0; ch < C; ++ch)
        {
            auto& h = tpHist[(size_t) ch];
            h[(size_t) tpPos] = x[ch][i];
            for (int p = 0; p < 4; ++p)
            {
                double y = 0;
                const auto& g = tpTaps[(size_t) p];
                for (int j = 0; j < 24; ++j) y += g[(size_t) j] * h[(size_t) ((tpPos - j) & 31)];
                tp = std::max (tp, std::abs (y));
            }
        }
    }
}

void StreamingAnalyzer::processSpectrum (const float* const* x, int n) noexcept
{
    int off = 0;
    while (off < n)
    {
        const int m = std::min (N - fill, n - off);
        for (int ch = 0; ch < C; ++ch)
            for (int i = 0; i < m; ++i) buf[(size_t) ch][(size_t) (fill + i)] = x[ch][off + i];
        fill += m; off += m;
        if (fill == N)
        {
            analyzeFrame();
            for (int ch = 0; ch < C; ++ch)
                std::copy (buf[(size_t) ch].begin() + H, buf[(size_t) ch].end(), buf[(size_t) ch].begin());
            fill = N - H;
        }
    }
}

void StreamingAnalyzer::analyzeFrame() noexcept
{
    double ms = 0;
    for (int ch = 0; ch < C; ++ch)
        for (int i = 0; i < N; ++i) ms += buf[(size_t) ch][(size_t) i] * buf[(size_t) ch][(size_t) i];
    if (ms / ((double) N * C) < 1e-7) return;

    // Pack windowed M (real) and S (imag) into one complex FFT.
    for (int i = 0; i < N; ++i)
    {
        const double l = buf[0][(size_t) i], r = C == 2 ? buf[1][(size_t) i] : 0.0;
        const double m = C == 2 ? 0.5 * (l + r) : l, s = C == 2 ? 0.5 * (l - r) : 0.0;
        fftBuf[(size_t) bitrev[(size_t) i]] = { m * win[(size_t) i], s * win[(size_t) i] };
    }
    for (int len = 2; len <= N; len <<= 1)
    {
        const int half = len / 2, step = N / len;
        for (int s = 0; s < N; s += len)
            for (int k = 0; k < half; ++k)
            {
                const auto t = twiddle[(size_t) (k * step)] * fftBuf[(size_t) (s + k + half)];
                const auto u = fftBuf[(size_t) (s + k)];
                fftBuf[(size_t) (s + k)] = u + t;
                fftBuf[(size_t) (s + k + half)] = u - t;
            }
    }
    for (int k = 0; k <= N / 2; ++k)
    {
        const auto zk = fftBuf[(size_t) (k % N)], zn = std::conj (fftBuf[(size_t) ((N - k) % N)]);
        const auto XM = 0.5 * (zk + zn);
        const auto XS = std::complex<double> (0, -0.5) * (zk - zn);
        binPM[(size_t) k] = std::norm (XM) * pscale[(size_t) k];
        binPS[(size_t) k] = std::norm (XS) * pscale[(size_t) k];
    }
    ++frames;
    for (int b = 0; b < kNumBands; ++b)
    {
        const auto& bw = bandW[(size_t) b];
        double pm = 0, ps = 0;
        for (size_t j = 0; j < bw.w.size(); ++j)
        {
            pm += bw.w[j] * binPM[(size_t) bw.first + j];
            ps += bw.w[j] * binPS[(size_t) bw.first + j];
        }
        sumM[(size_t) b] += pm;
        sumS[(size_t) b] += ps;
        const double lvl = 10.0 * std::log10 (pm + ps + 1e-30);
        const double d = lvl - wMean[(size_t) b];
        wMean[(size_t) b] += d / (double) frames;
        wM2[(size_t) b] += d * (lvl - wMean[(size_t) b]);
    }
}

TrackStats StreamingAnalyzer::computeStats() const
{
    TrackStats s;
    s.sampleRate = fs; s.channels = C; s.samples = samples;

    if (hm.total > 0)
    {
        double sz = 0; int64_t c = 0;
        for (int i = 0; i < LoudnessHistogram::kBins; ++i) { sz += hm.sumz[(size_t) i]; c += hm.count[(size_t) i]; }
        const double gate = -0.691 + 10.0 * std::log10 (sz / (double) c) - 10.0;
        double kz = 0; int64_t kc = 0;
        for (int i = 0; i < LoudnessHistogram::kBins; ++i)
            if (hm.centre (i) > gate) { kz += hm.sumz[(size_t) i]; kc += hm.count[(size_t) i]; }
        if (kc > 0) s.integratedLufs = lufs (kz / (double) kc);
        s.maxMomentaryLufs = hm.maxL;
    }
    if (hs.total > 0)
    {
        double sz = 0; int64_t c = 0;
        for (int i = 0; i < LoudnessHistogram::kBins; ++i) { sz += hs.sumz[(size_t) i]; c += hs.count[(size_t) i]; }
        const double gate = -0.691 + 10.0 * std::log10 (sz / (double) c) - 20.0;
        auto p10 = hs.percentile (10, gate), p95 = hs.percentile (95, gate);
        if (p10 && p95) s.lraLu = *p95 - *p10;
        s.maxShortTermLufs = hs.maxL;
        const double ps[7] = { 5, 10, 25, 50, 75, 90, 95 };
        for (int k = 0; k < 7; ++k) s.shortTermPercentiles[(size_t) k] = hs.percentile (ps[k]);
        for (int i = 0; i < LoudnessHistogram::kBins; ++i)
            s.shortTermHistogram[(size_t) std::min (i / 100, 69)] += hs.count[(size_t) i];
    }

    s.samplePeakDbfs = db20 (peak);
    s.rmsDbfs = samples > 0 ? db10 (sumSq / ((double) samples * C)) : std::nullopt;
    s.truePeakDbtp = db20 (std::max (tp, peak));
    if (s.samplePeakDbfs && s.rmsDbfs) s.crestDb = *s.samplePeakDbfs - *s.rmsDbfs;
    if (s.truePeakDbtp && s.integratedLufs) s.plrDb = *s.truePeakDbtp - *s.integratedLufs;

    s.frames = frames;
    const double nyq95 = 0.95 * fs / 2.0;
    for (int b = 0; b < kNumBands; ++b)
    {
        const double tot = sumM[(size_t) b] + sumS[(size_t) b];
        if (frames > 0 && tot / (double) frames >= 1e-20)
        {
            s.powerDb[(size_t) b] = 10.0 * std::log10 (tot / (double) frames);
            s.width[(size_t) b] = sumS[(size_t) b] / tot;
            s.stdDb[(size_t) b] = std::sqrt (std::max (0.0, wM2[(size_t) b] / (double) frames));
        }
        s.available[(size_t) b] = bandCenters()[(size_t) b] * std::pow (2.0, 1.0 / 12.0) <= nyq95;
    }
    return s;
}

// ------------------------------------------------------------------ JSON
namespace
{
std::string num (double v) { char b[40]; std::snprintf (b, sizeof b, "%.17g", v); return b; }
std::string opt (const Opt& v) { return v ? num (*v) : "null"; }
template <typename T, size_t N, typename F>
std::string arr (const std::array<T, N>& a, F f)
{
    std::string s = "[";
    for (size_t i = 0; i < N; ++i) { if (i) s += ","; s += f (a[i]); }
    return s + "]";
}
} // namespace

std::string TrackStats::toJson (const std::string& sourceJson) const
{
    static const char* pn[7] = { "p5", "p10", "p25", "p50", "p75", "p90", "p95" };
    std::string pct = "{";
    for (int k = 0; k < 7; ++k) { if (k) pct += ","; pct += "\"" + std::string (pn[k]) + "\":" + opt (shortTermPercentiles[(size_t) k]); }
    pct += "}";
    std::string j = "{\"format\":\"tk.track_stats\",\"version\":1,";
    j += "\"analyzer\":{\"impl\":\"cpp\",\"core_version\":" + std::to_string (kCoreVersion) + "},";
    j += "\"source\":" + sourceJson + ",";
    j += "\"sample_rate\":" + num (sampleRate) + ",\"channels\":" + std::to_string (channels) + ",\"samples\":" + std::to_string (samples) + ",";
    j += "\"loudness\":{\"integrated_lufs\":" + opt (integratedLufs) + ",\"lra_lu\":" + opt (lraLu)
       + ",\"max_momentary_lufs\":" + opt (maxMomentaryLufs) + ",\"max_short_term_lufs\":" + opt (maxShortTermLufs)
       + ",\"short_term_percentiles\":" + pct
       + ",\"short_term_histogram\":{\"lo\":-70,\"step\":1,\"counts\":" + arr (shortTermHistogram, [] (int64_t v) { return std::to_string (v); }) + "}},";
    j += "\"peak\":{\"sample_peak_dbfs\":" + opt (samplePeakDbfs) + ",\"true_peak_dbtp\":" + opt (truePeakDbtp)
       + ",\"rms_dbfs\":" + opt (rmsDbfs) + ",\"crest_db\":" + opt (crestDb) + ",\"plr_db\":" + opt (plrDb) + "},";
    j += "\"spectrum\":{\"band_centers_hz\":" + arr (bandCenters(), [] (double v) { return num (v); })
       + ",\"power_db\":" + arr (powerDb, opt) + ",\"std_db\":" + arr (stdDb, opt) + ",\"width\":" + arr (width, opt)
       + ",\"available\":" + arr (available, [] (bool v) { return std::string (v ? "true" : "false"); })
       + ",\"frames\":" + std::to_string (frames) + "}}";
    return j;
}
} // namespace tk::analysis
