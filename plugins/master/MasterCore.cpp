#include "MasterCore.h"

#include <algorithm>
#include <cmath>
#include <complex>

namespace tk::master
{
using tk::analysis::TrackStats;

// ------------------------------------------------------------------ profiles / config
juce::File profilesDirectory()
{
    juce::File cfg;
    auto env = juce::SystemStats::getEnvironmentVariable ("TK_CONFIG", {});
    if (env.isNotEmpty())
        cfg = juce::File (env);
    else
        cfg = juce::File::getSpecialLocation (juce::File::userApplicationDataDirectory)
                  .getChildFile ("ReaperToolkit").getChildFile ("config.json");
    auto v = juce::JSON::parse (cfg);
    auto dir = v.getProperty ("profiles_dir", juce::var()).toString();
    return dir.isNotEmpty() ? juce::File (dir) : juce::File();
}

juce::Array<juce::File> listProfiles()
{
    juce::Array<juce::File> out;
    auto dir = profilesDirectory();
    if (dir.isDirectory())
        out = dir.findChildFiles (juce::File::findFiles, false, "*.profile.json");
    std::sort (out.begin(), out.end(), [] (const juce::File& a, const juce::File& b)
               { return a.getFileName().compareIgnoreCase (b.getFileName()) < 0; });
    return out;
}

static bool num (const juce::var& v, double& out)
{
    if (v.isDouble() || v.isInt() || v.isInt64()) { out = (double) v; return true; }
    return false;
}

std::optional<TrackStats> trackStatsFromJson (const juce::var& v, juce::String* error)
{
    auto fail = [&] (const juce::String& m) -> std::optional<TrackStats> { if (error) *error = m; return std::nullopt; };
    if (v["format"].toString() != "tk.track_stats" || (int) v["version"] != 1) return fail ("not tk.track_stats v1");
    auto opt = [] (const juce::var& x) -> tk::analysis::Opt { return x.isVoid() || x.isUndefined() ? tk::analysis::Opt {} : tk::analysis::Opt ((double) x); };
    TrackStats s;
    s.sampleRate = (double) v["sample_rate"];
    s.channels = (int) v["channels"];
    s.samples = (int64_t) (double) v["samples"];
    const auto& L = v["loudness"];
    s.integratedLufs = opt (L["integrated_lufs"]); s.lraLu = opt (L["lra_lu"]);
    s.maxMomentaryLufs = opt (L["max_momentary_lufs"]); s.maxShortTermLufs = opt (L["max_short_term_lufs"]);
    const char* pk[] = { "p5", "p10", "p25", "p50", "p75", "p90", "p95" };
    for (int i = 0; i < 7; ++i) s.shortTermPercentiles[(size_t) i] = opt (L["short_term_percentiles"][pk[i]]);
    if (auto* c = L["short_term_histogram"]["counts"].getArray())
        for (int i = 0; i < juce::jmin (70, c->size()); ++i) s.shortTermHistogram[(size_t) i] = (int64_t) (double) (*c)[i];
    const auto& P = v["peak"];
    s.samplePeakDbfs = opt (P["sample_peak_dbfs"]); s.truePeakDbtp = opt (P["true_peak_dbtp"]);
    s.rmsDbfs = opt (P["rms_dbfs"]); s.crestDb = opt (P["crest_db"]); s.plrDb = opt (P["plr_db"]);
    const auto& S = v["spectrum"];
    auto* pw = S["power_db"].getArray(); auto* sd = S["std_db"].getArray(); auto* wd = S["width"].getArray(); auto* av = S["available"].getArray();
    if (! pw || ! wd || ! av || pw->size() != kBands || wd->size() != kBands || av->size() != kBands) return fail ("spectrum arrays missing");
    for (int b = 0; b < kBands; ++b)
    {
        s.powerDb[(size_t) b] = opt ((*pw)[b]);
        if (sd && sd->size() == kBands) s.stdDb[(size_t) b] = opt ((*sd)[b]);
        s.width[(size_t) b] = opt ((*wd)[b]);
        s.available[(size_t) b] = (bool) (*av)[b];
    }
    s.frames = (int64_t) (double) S["frames"];
    if (s.channels != 2) return fail ("mix analysis is not stereo");
    return s;
}

Profile loadProfile (const juce::File& f, juce::String* error)
{
    Profile p;
    p.path = f.getFullPathName();
    auto v = juce::JSON::parse (f);
    auto fail = [&] (const juce::String& m) { if (error) *error = m; return Profile {}; };
    if (v.getProperty ("format", {}).toString() != "tk.profile" || (int) v.getProperty ("version", 0) != 1)
        return fail ("not a tk.profile v1 file: " + f.getFileName());
    p.name = v.getProperty ("name", f.getFileNameWithoutExtension()).toString();
    auto sp = v.getProperty ("spectrum", {});
    auto rel = sp.getProperty ("rel_db_mean", {});
    auto conf = sp.getProperty ("confidence", {});
    auto wid = v.getProperty ("width", {}).getProperty ("mean", {});
    if (! rel.isArray() || rel.size() != kBands || ! conf.isArray() || conf.size() != kBands)
        return fail ("profile spectrum arrays missing");
    for (int b = 0; b < kBands; ++b)
    {
        p.hasRel[(size_t) b] = num (rel[b], p.relDb[(size_t) b]);
        double c = 0; num (conf[b], c); p.confidence[(size_t) b] = juce::jlimit (0.0, 1.0, c);
        if (wid.isArray() && wid.size() == kBands)
            p.hasWidth[(size_t) b] = num (wid[b], p.width[(size_t) b]);
    }
    if (! num (v.getProperty ("loudness", {}).getProperty ("integrated_lufs", {}).getProperty ("mean", {}), p.targetLufs))
        return fail ("profile has no integrated loudness");
    num (v.getProperty ("true_peak_dbtp", {}).getProperty ("mean", {}), p.truePeakMean);
    {
        const auto pct = v.getProperty ("loudness", {}).getProperty ("short_term_percentiles", {});
        num (pct.getProperty ("p10", {}).getProperty ("mean", {}), p.stP10);
        num (pct.getProperty ("p50", {}).getProperty ("mean", {}), p.stP50);
        num (pct.getProperty ("p95", {}).getProperty ("mean", {}), p.stP95);
        num (v.getProperty ("loudness", {}).getProperty ("lra_lu", {}).getProperty ("mean", {}), p.lraMean);
    }
    p.valid = true;
    return p;
}

// ------------------------------------------------------------------ helpers
double kWeightPower (double f, double fs)
{
    // BS.1770 pre-filter, coefficients designed for fs as in libebur128.
    auto resp = [] (double b0, double b1, double b2, double a1, double a2, double w)
    {
        std::complex<double> z1 = std::polar (1.0, -w), z2 = z1 * z1;
        auto h = (b0 + b1 * z1 + b2 * z2) / (1.0 + a1 * z1 + a2 * z2);
        return std::norm (h);
    };
    const double w = 2.0 * juce::MathConstants<double>::pi * f / fs;
    double f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
    double K = std::tan (juce::MathConstants<double>::pi * f0 / fs);
    double Vh = std::pow (10.0, G / 20.0), Vb = std::pow (Vh, 0.4996667741545416);
    double a0 = 1.0 + K / Q + K * K;
    double h1 = resp ((Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0,
                      2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0, w);
    f0 = 38.13547087602444; Q = 0.5003270373238773;
    K = std::tan (juce::MathConstants<double>::pi * f0 / fs);
    a0 = 1.0 + K / Q + K * K;
    double h2 = resp (1.0, -2.0, 1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0, w);
    return h1 * h2;
}

static void smooth3 (BandArray& x, int passes)
{
    for (int p = 0; p < passes; ++p)
    {
        BandArray y = x;
        for (int b = 0; b < kBands; ++b)
        {
            const double l = x[(size_t) std::max (0, b - 1)], r = x[(size_t) std::min (kBands - 1, b + 1)];
            y[(size_t) b] = 0.25 * l + 0.5 * x[(size_t) b] + 0.25 * r;
        }
        x = y;
    }
}

static bool fillNearest (BandArray& x, const std::array<bool, kBands>& ok)
{
    int first = -1;
    for (int b = 0; b < kBands; ++b) if (ok[(size_t) b]) { first = b; break; }
    if (first < 0) return false;
    double last = x[(size_t) first];
    for (int b = 0; b < kBands; ++b)
    {
        if (ok[(size_t) b]) last = x[(size_t) b];
        else if (b < first) x[(size_t) b] = x[(size_t) first];
        else x[(size_t) b] = last;
    }
    return true;
}

static bool bandInErrorRange (int b, const Profile& p)
{
    const double fc = tk::analysis::bandCenters()[(size_t) b];
    return fc >= 30.0 && fc <= 16000.0 && p.confidence[(size_t) b] >= 0.5;
}

double spectralErrorDb (const TrackStats& s, const Profile& p)
{
    if (! s.integratedLufs) return 0;
    double acc = 0; int n = 0;
    for (int b = 0; b < kBands; ++b)
        if (bandInErrorRange (b, p) && p.hasRel[(size_t) b] && s.available[(size_t) b] && s.powerDb[(size_t) b])
        {
            const double e = (*s.powerDb[(size_t) b] - *s.integratedLufs) - p.relDb[(size_t) b];
            acc += e * e; ++n;
        }
    return n ? std::sqrt (acc / n) : 0.0;
}

double widthErrorRms (const TrackStats& s, const Profile& p)
{
    double acc = 0; int n = 0;
    for (int b = 0; b < kBands; ++b)
        if (bandInErrorRange (b, p) && p.hasWidth[(size_t) b] && s.available[(size_t) b] && s.width[(size_t) b])
        {
            const double e = *s.width[(size_t) b] - p.width[(size_t) b];
            acc += e * e; ++n;
        }
    return n ? std::sqrt (acc / n) : 0.0;
}

// ------------------------------------------------------------------ dynamics helpers
double compressorGainDb (double x, double T, double R, double W) noexcept
{
    if (R <= 1.0) return 0.0;
    const double over = x - T, slope = 1.0 / R - 1.0;
    if (2.0 * over <= -W) return 0.0;
    if (W <= 0.0 || 2.0 * over >= W) return over * slope;
    const double u = over + 0.5 * W;
    return slope * u * u / (2.0 * W);
}

double predictLoudnessDeltaDb (const std::array<int64_t, 70>& hist, double offsetDb, double T, double R, double W)
{
    double e0 = 0, e1 = 0;
    for (int i = 0; i < 70; ++i)
    {
        if (hist[(size_t) i] <= 0) continue;
        const double L = -70.0 + i + 0.5 + offsetDb;
        const double c = (double) hist[(size_t) i];
        e0 += c * std::pow (10.0, L / 10.0);
        e1 += c * std::pow (10.0, (L + compressorGainDb (L, T, R, W)) / 10.0);
    }
    return (e0 > 0 && e1 > 0) ? 10.0 * std::log10 (e1 / e0) : 0.0;
}

double glueThresholdRelDb (double amount) noexcept { return 4.0 - 8.0 * juce::jlimit (0.0, 1.0, amount); }

double predictGlueDeltaDb (const MatchResult& m, double amount)
{
    if (! m.valid || amount <= 0.0) return 0.0;
    const double T = m.targetLufs + glueThresholdRelDb (amount);
    double e0 = 0, e1 = 0;
    for (int i = 0; i < 70; ++i)
    {
        if (m.stHist[(size_t) i] <= 0) continue;
        double L = -70.0 + i + 0.5 + m.eqLoudnessDeltaDb;                       // after the match EQ
        L += compressorGainDb (L, m.dynThresholdDb, m.dynRatio, m.dynKneeDb);   // after dynamics
        L += m.gainDb;                                                          // at the target level
        const double c = (double) m.stHist[(size_t) i];
        e0 += c * std::pow (10.0, L / 10.0);
        e1 += c * std::pow (10.0, (L + compressorGainDb (L, T, kGlueRatio, kGlueKneeDb)) / 10.0);
    }
    return (e0 > 0 && e1 > 0) ? 10.0 * std::log10 (e1 / e0) : 0.0;
}

// ------------------------------------------------------------------ match
MatchResult computeMatch (const TrackStats& in, const Profile& p, const MatchSettings& s)
{
    MatchResult r;
    if (! p.valid || ! in.integratedLufs || in.channels != 2) return r;
    const double I = *in.integratedLufs;
    const auto& fcs = tk::analysis::bandCenters();
    BandArray d {};
    std::array<bool, kBands> ok {};
    for (int b = 0; b < kBands; ++b)
    {
        const auto i = (size_t) b;
        ok[i] = in.available[i] && in.powerDb[i].has_value() && p.hasRel[i];
        if (ok[i])
            d[i] = juce::jlimit (-s.maxCutDb, s.maxBoostDb, (p.relDb[i] - (*in.powerDb[i] - I)) * p.confidence[i]);
    }
    if (! fillNearest (d, ok)) return r;
    smooth3 (d, 2);
    for (auto& v : d) v = juce::jlimit (-s.maxCutDb, s.maxBoostDb, v * s.eqAmount);

    BandArray mAdj {}, sAdj {};
    for (int b = 0; b < kBands; ++b)
    {
        const auto i = (size_t) b;
        if (! (ok[i] && in.width[i] && p.hasWidth[i])) continue;
        const double w = *in.width[i];
        if (w < 1e-4 || w > 1.0 - 1e-4) continue;
        double w2 = w + s.widthAmount * p.confidence[i] * (p.width[i] - w);
        if (fcs[i] < s.monoBelowHz) w2 = std::min (w2, w);
        w2 = juce::jlimit (1e-4, 1.0 - 1e-4, w2);
        mAdj[i] = juce::jlimit (-s.maxSideDb, s.maxSideDb, 10.0 * std::log10 ((1.0 - w2) / (1.0 - w)));
        sAdj[i] = juce::jlimit (-s.maxSideDb, s.maxSideDb, 10.0 * std::log10 (w2 / w));
    }
    smooth3 (mAdj, 1);
    smooth3 (sAdj, 1);
    double num = 0, den = 0;
    for (int b = 0; b < kBands; ++b)
    {
        const auto i = (size_t) b;
        r.midDb[i] = d[i] + mAdj[i];
        r.sideDb[i] = d[i] + sAdj[i];
        if (ok[i])
        {
            const double P = std::pow (10.0, *in.powerDb[i] / 10.0);
            const double w = in.width[i] ? *in.width[i] : 0.0;
            const double k = kWeightPower (fcs[i], in.sampleRate);
            den += k * P;
            num += k * P * ((1.0 - w) * std::pow (10.0, r.midDb[i] / 10.0) + w * std::pow (10.0, r.sideDb[i] / 10.0));
        }
    }
    r.inputLufs = I;
    r.targetLufs = p.targetLufs;
    r.eqLoudnessDeltaDb = (den > 0 && num > 0) ? 10.0 * std::log10 (num / den) : 0.0;

    // Dynamics match. Short-term loudness spread S = p95 - p10. A compressor with threshold T (p10 <= T <= p95) and
    // ratio R leaves p10 alone and maps p95 to T + (p95 - T)/R, so the new spread is (T - p10) + (p95 - T)/R.
    // First try T = p50 and solve R; if that needs more than maxRatio (e.g. distinct quiet and loud sections, where
    // p50 - p10 alone is wider than the profile's spread), use maxRatio and lower T to reach the target spread
    // (never below p10). The ratio is then scaled by the amount; the threshold stays.
    r.stHist = in.shortTermHistogram;
    const auto& q = in.shortTermPercentiles;
    if (q[1] && q[3] && q[6] && ! std::isnan (p.stP10) && ! std::isnan (p.stP95))
    {
        const double a = *q[3] - *q[1], b = *q[6] - *q[3];
        r.inputSpreadLu = *q[6] - *q[1];
        r.profileSpreadLu = p.stP95 - p.stP10;
        if (s.dynAmount > 0.0 && r.inputSpreadLu > r.profileSpreadLu + 0.5 && b > 0.0)
        {
            const double d2 = r.profileSpreadLu - a;
            double R = 0, T = *q[3];
            if (d2 > 0.5 && b / d2 <= s.maxRatio)
                R = std::max (1.0, b / d2);
            else
            {
                R = s.maxRatio;
                T = *q[1] + (r.profileSpreadLu - r.inputSpreadLu / R) / (1.0 - 1.0 / R);
                T = juce::jlimit (*q[1], *q[3], T);
            }
            r.dynRatio = 1.0 + juce::jlimit (0.0, 1.0, s.dynAmount) * (R - 1.0);
            r.dynThresholdDb = T + r.eqLoudnessDeltaDb;
            r.dynLoudnessDeltaDb = predictLoudnessDeltaDb (r.stHist, r.eqLoudnessDeltaDb, r.dynThresholdDb,
                                                           r.dynRatio, r.dynKneeDb);
        }
    }
    r.gainDb = p.targetLufs - I - r.eqLoudnessDeltaDb - r.dynLoudnessDeltaDb;
    r.spectralErrorBeforeDb = spectralErrorDb (in, p);
    r.valid = true;
    return r;
}

// ------------------------------------------------------------------ FIR design
int firLengthFor (double fs)
{
    int n = 1;
    while (n < (int) std::ceil (0.17 * fs)) n <<= 1;
    return n;
}

std::vector<float> designMatchFir (const BandArray& bandDb, double fs, int n)
{
    const auto& fcs = tk::analysis::bandCenters();
    int order = 0;
    while ((1 << order) < n) ++order;
    juce::dsp::FFT fft (order);
    std::vector<juce::dsp::Complex<float>> spec ((size_t) n), out ((size_t) n);
    auto gainAt = [&] (double f)
    {
        if (f <= fcs[0]) return bandDb[0];
        if (f >= fcs[kBands - 1]) return bandDb[kBands - 1];
        const double x = std::log2 (f);
        int b = 0;
        while (b < kBands - 2 && fcs[(size_t) b + 1] < f) ++b;
        const double x0 = std::log2 (fcs[(size_t) b]), x1 = std::log2 (fcs[(size_t) b + 1]);
        const double t = (x - x0) / (x1 - x0);
        return bandDb[(size_t) b] * (1.0 - t) + bandDb[(size_t) b + 1] * t;
    };
    for (int i = 0; i <= n / 2; ++i)
    {
        const float mag = (float) std::pow (10.0, gainAt (i * fs / n) / 20.0);
        spec[(size_t) i] = { mag, 0.0f };
        if (i > 0 && i < n / 2) spec[(size_t) (n - i)] = { mag, 0.0f };
    }
    fft.perform (spec.data(), out.data(), true);
    // Normalise using the inverse of a flat spectrum (handles the library's inverse scaling convention).
    std::vector<juce::dsp::Complex<float>> flat ((size_t) n, { 1.0f, 0.0f }), flatOut ((size_t) n);
    fft.perform (flat.data(), flatOut.data(), true);
    const float scale = 1.0f / flatOut[0].real();
    std::vector<float> h ((size_t) n);
    for (int i = 0; i < n; ++i)
    {
        const int src = (i + n / 2) % n;                   // circular shift: delay n/2
        const double win = 0.5 - 0.5 * std::cos (2.0 * juce::MathConstants<double>::pi * i / n);
        h[(size_t) i] = (float) (out[(size_t) src].real() * scale * win);
    }
    return h;
}

// ------------------------------------------------------------------ limiter
void TruePeakLimiter::prepare (double fs, int channels)
{
    C = channels;
    L = std::max (16, (int) std::round (0.002 * fs));
    relCoef = std::exp (-1.0 / (0.08 * fs));
    taps = tk::analysis::truePeakTaps();
    hist.assign ((size_t) C, std::vector<double> (32, 0.0));
    D = L + kTpDelay;
    delay.assign ((size_t) C, std::vector<float> ((size_t) D + 1, 0.0f));
    dqCap = L + 4;
    dqVal.assign ((size_t) dqCap, 1.0);
    dqIdx.assign ((size_t) dqCap, 0);
    boxBuf.assign ((size_t) L, 1.0);
    reset();
}

void TruePeakLimiter::reset()
{
    for (auto& h : hist) std::fill (h.begin(), h.end(), 0.0);
    for (auto& d : delay) std::fill (d.begin(), d.end(), 0.0f);
    std::fill (boxBuf.begin(), boxBuf.end(), 1.0);
    boxSum = (double) L; boxPos = 0; hpos = 0; dpos = 0; t = 0; rel = 1.0;
    dqHead = dqTail = 0; grDb = 0; prevPk = 0;
}

void TruePeakLimiter::process (float* const* ch, int n) noexcept
{
    double minA = 1.0;
    for (int i = 0; i < n; ++i, ++t)
    {
        double pk = 0;
        hpos = (hpos + 1) & 31;
        for (int c = 0; c < C; ++c)
        {
            auto& h = hist[(size_t) c];
            h[(size_t) hpos] = ch[c][i];
            for (int p = 0; p < 4; ++p)
            {
                double acc = 0;
                for (int k = 0; k < 24; ++k)
                    acc += taps[(size_t) p][(size_t) k] * h[(size_t) ((hpos - k) & 31)];
                pk = std::max (pk, std::abs (acc));
            }
            pk = std::max (pk, std::abs (h[(size_t) ((hpos - kTpDelay) & 31)]));
        }
        const double pk2 = std::max (pk, prevPk);   // interpolated points sit on both sides of the sample
        prevPk = pk;
        const double greq = pk2 > ceiling ? ceiling / pk2 : 1.0;
        const long long s = t - kTpDelay;

        // sliding minimum over indices [s - L, s]
        while (dqTail != dqHead && dqVal[(size_t) ((dqTail - 1 + dqCap) % dqCap)] >= greq)
            dqTail = (dqTail - 1 + dqCap) % dqCap;
        dqVal[(size_t) dqTail] = greq; dqIdx[(size_t) dqTail] = s;
        dqTail = (dqTail + 1) % dqCap;
        while (dqIdx[(size_t) dqHead] < s - L)
            dqHead = (dqHead + 1) % dqCap;
        const double m = dqVal[(size_t) dqHead];

        rel = (m < rel) ? m : m + (rel - m) * relCoef;
        boxSum += rel - boxBuf[(size_t) boxPos];
        boxBuf[(size_t) boxPos] = rel;
        boxPos = (boxPos + 1) % L;
        const double a = std::min (1.0, boxSum / L);
        minA = std::min (minA, a);

        const int rpos = (dpos + 1) % (D + 1);      // oldest sample: delayed by D
        for (int c = 0; c < C; ++c)
        {
            auto& d = delay[(size_t) c];
            d[(size_t) dpos] = ch[c][i];
            ch[c][i] = (float) (d[(size_t) rpos] * a);
        }
        dpos = (dpos + 1) % (D + 1);
    }
    // re-sum the box to stop floating-point drift
    double sum = 0;
    for (auto v : boxBuf) sum += v;
    boxSum = sum;
    grDb = 20.0 * std::log10 (std::max (minA, 1e-9));
}

// ------------------------------------------------------------------ compressor
double Compressor::Biquad::run (double x, int c) noexcept
{
    const double y = b0 * x + z1[c];
    z1[c] = b1 * x - a1 * y + z2[c];
    z2[c] = b2 * x - a2 * y;
    return y;
}

void Compressor::prepare (double sampleRate)
{
    fs = sampleRate;
    // BS.1770 K-weighting at fs (same design as libebur128 / the analysis core)
    const double pi = juce::MathConstants<double>::pi;
    double f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
    double K = std::tan (pi * f0 / fs);
    double Vh = std::pow (10.0, G / 20.0), Vb = std::pow (Vh, 0.4996667741545416);
    double a0 = 1.0 + K / Q + K * K;
    shelf.b0 = (Vh + Vb * K / Q + K * K) / a0; shelf.b1 = 2.0 * (K * K - Vh) / a0; shelf.b2 = (Vh - Vb * K / Q + K * K) / a0;
    shelf.a1 = 2.0 * (K * K - 1.0) / a0;        shelf.a2 = (1.0 - K / Q + K * K) / a0;
    f0 = 38.13547087602444; Q = 0.5003270373238773;
    K = std::tan (pi * f0 / fs);
    a0 = 1.0 + K / Q + K * K;
    hp.b0 = 1.0; hp.b1 = -2.0; hp.b2 = 1.0;
    hp.a1 = 2.0 * (K * K - 1.0) / a0; hp.a2 = (1.0 - K / Q + K * K) / a0;
    reset();
}

void Compressor::reset()
{
    for (auto* f : { &shelf, &hp }) { f->z1[0] = f->z1[1] = f->z2[0] = f->z2[1] = 0; }
    ms = 0; gDb = 0; grDb = 0;
}

void Compressor::process (float* L, float* R, int n, const Settings& st) noexcept
{
    const double ad = std::exp (-1.0 / (std::max (0.1, st.detectorMs) * 1e-3 * fs));
    const double aa = std::exp (-1.0 / (std::max (0.1, st.attackMs) * 1e-3 * fs));
    const double ar = std::exp (-1.0 / (std::max (0.1, st.releaseMs) * 1e-3 * fs));
    double minG = 0;
    for (int i = 0; i < n; ++i)
    {
        const double kl = hp.run (shelf.run (L[i], 0), 0), kr = hp.run (shelf.run (R[i], 1), 1);
        ms = ad * ms + (1.0 - ad) * (kl * kl + kr * kr);
        const double level = -0.691 + 10.0 * std::log10 (ms + 1e-20);
        const double target = compressorGainDb (level, st.thresholdDb, st.ratio, st.kneeDb);
        gDb = target < gDb ? aa * gDb + (1.0 - aa) * target : ar * gDb + (1.0 - ar) * target;
        if (gDb > -1e-9) continue;      // no gain change: audio passes bit-exact
        const float g = (float) std::pow (10.0, gDb / 20.0);
        L[i] *= g; R[i] *= g;
        minG = std::min (minG, gDb);
    }
    grDb = minG;
}

// ------------------------------------------------------------------ colour (saturation + exciter)
double Colour::Biquad::run (double x, int c) noexcept
{
    const double y = b0 * x + z1[c];
    z1[c] = b1 * x - a1 * y + z2[c];
    z2[c] = b2 * x - a2 * y;
    return y;
}

void Colour::highpass (Biquad& f, double fc, double sr)
{
    // RBJ 2nd-order Butterworth high-pass
    const double w = 2.0 * juce::MathConstants<double>::pi * juce::jlimit (5.0, 0.45 * sr, fc) / sr;
    const double cw = std::cos (w), al = std::sin (w) / (2.0 * 0.7071067811865476), a0 = 1.0 + al;
    f.b0 = (1.0 + cw) / 2.0 / a0; f.b1 = -(1.0 + cw) / a0; f.b2 = f.b0;
    f.a1 = -2.0 * cw / a0; f.a2 = (1.0 - al) / a0;
}

void Colour::prepare (double sampleRate, int maxBlock)
{
    fs = sampleRate;
    os = std::make_unique<juce::dsp::Oversampling<float>> (2, 2, juce::dsp::Oversampling<float>::filterHalfBandFIREquiripple,
                                                             true, true);
    os->initProcessing ((size_t) maxBlock);
    osLatency = (int) std::lround (os->getLatencyInSamples());
    osFs = fs * 4.0;
    dly.assign (2, std::vector<float> ((size_t) osLatency + 1, 0.0f));
    wetBuf.setSize (2, maxBlock);
    highpass (dcBlock, 10.0, osFs);
    lastExciteHz = -1;
    wetSm.reset (fs, 0.02);
    satSm.reset (osFs, 0.05);
    exSm.reset (osFs, 0.05);
    reset();
}

void Colour::reset()
{
    if (os) os->reset();
    for (auto* f : { &exHp1, &exHp2, &dcBlock }) { f->z1[0] = f->z1[1] = f->z2[0] = f->z2[1] = 0; }
    for (auto& d : dly) std::fill (d.begin(), d.end(), 0.0f);
    dpos = 0;
    wetSm.setCurrentAndTargetValue (0.0f);
}

void Colour::process (float* L, float* R, int n, double sat, double ex, double hz) noexcept
{
    // dry path delayed by the oversampler's latency (keeps the plugin's latency constant)
    float* dl = wetBuf.getWritePointer (0);
    float* dr = wetBuf.getWritePointer (1);
    const int D = osLatency + 1;
    for (int i = 0; i < n; ++i)
    {
        dly[0][(size_t) dpos] = L[i]; dly[1][(size_t) dpos] = R[i];
        const int rp = (dpos + 1) % D;
        dl[i] = dly[0][(size_t) rp]; dr[i] = dly[1][(size_t) rp];
        dpos = rp;
    }
    const bool on = sat > 0.0 || ex > 0.0;
    if (on && wetSm.getCurrentValue() == 0.0f && wetSm.getTargetValue() == 0.0f)
    {
        os->reset();                                     // starting from idle: no stale oversampler state
        satSm.setCurrentAndTargetValue (0.0f);
        exSm.setCurrentAndTargetValue (0.0f);
        for (auto* f : { &exHp1, &exHp2, &dcBlock }) { f->z1[0] = f->z1[1] = f->z2[0] = f->z2[1] = 0; }
    }
    wetSm.setTargetValue (on ? 1.0f : 0.0f);
    if (! on && ! wetSm.isSmoothing())
    {
        std::copy (dl, dl + n, L); std::copy (dr, dr + n, R);
        return;
    }
    if (hz != lastExciteHz) { highpass (exHp1, hz, osFs); highpass (exHp2, hz, osFs); lastExciteHz = hz; }
    satSm.setTargetValue ((float) juce::jlimit (0.0, 1.0, sat));
    exSm.setTargetValue ((float) juce::jlimit (0.0, 1.0, ex));

    float* chans[2] = { L, R };
    juce::dsp::AudioBlock<float> block (chans, 2, (size_t) n);
    auto up = os->processSamplesUp (block);
    float* u0 = up.getChannelPointer (0);
    float* u1 = up.getChannelPointer (1);
    const double bias = 0.2, tb = std::tanh (bias), slope0 = 1.0 - tb * tb;
    for (size_t i = 0; i < up.getNumSamples(); ++i)
    {
        const double sa = satSm.getNextValue(), ea = exSm.getNextValue();
        // Saturation: asymmetric tanh (even + odd harmonics), drive up to +18 dB, faded in over the first quarter
        // of the knob, unity small-signal gain. Exciter: full-wave rectified high band (scale-free even harmonics),
        // high-passed again at the same frequency so only the new upper harmonics are added.
        const double k = std::pow (10.0, 18.0 * sa / 20.0), m = std::min (1.0, 4.0 * sa);
        float* ch[2] = { u0, u1 };
        for (int c = 0; c < 2; ++c)
        {
            double x = ch[c][i];
            if (sa > 0.0)
            {
                const double y = (std::tanh (k * x + bias) - tb) / (k * slope0);
                x = dcBlock.run ((1.0 - m) * x + m * y, c);
            }
            if (ea > 0.0)
            {
                const double h = exHp1.run (x, c);
                x += ea * exHp2.run (std::abs (h), c);
            }
            ch[c][i] = (float) x;
        }
    }
    os->processSamplesDown (block);
    for (int i = 0; i < n; ++i)
    {
        const float w = wetSm.getNextValue();
        L[i] = dl[i] + w * (L[i] - dl[i]);
        R[i] = dr[i] + w * (R[i] - dr[i]);
    }
}

// ------------------------------------------------------------------ engine
MasterEngine::MasterEngine() = default;

static juce::AudioBuffer<float> toBuffer (const std::vector<float>& h)
{
    juce::AudioBuffer<float> b (1, (int) h.size());
    std::copy (h.begin(), h.end(), b.getWritePointer (0));
    return b;
}

void MasterEngine::prepare (double sampleRate, int block)
{
    prepareWith (sampleRate, block, nullptr);
}

void MasterEngine::prepareWith (double sampleRate, int block, const MatchResult* initial)
{
    fs = sampleRate;
    maxBlock = std::max (block, 1);
    firLen = firLengthFor (fs);
    BandArray zero {};
    const auto& mid = (initial && initial->valid) ? initial->midDb : zero;
    const auto& side = (initial && initial->valid) ? initial->sideDb : zero;
    convMid.loadImpulseResponse (toBuffer (designMatchFir (mid, fs, firLen)), fs, juce::dsp::Convolution::Stereo::no,
                                 juce::dsp::Convolution::Trim::no, juce::dsp::Convolution::Normalise::no);
    convSide.loadImpulseResponse (toBuffer (designMatchFir (side, fs, firLen)), fs, juce::dsp::Convolution::Stereo::no,
                                  juce::dsp::Convolution::Trim::no, juce::dsp::Convolution::Normalise::no);
    matchGainDb.store ((initial && initial->valid) ? initial->gainDb : 0.0);
    if (initial && initial->valid)
    {
        dynThr.store (initial->dynThresholdDb); dynRatio.store (initial->dynRatio); dynKnee.store (initial->dynKneeDb);
        targetLufs.store (initial->targetLufs);
    }
    dynComp.prepare (fs);
    glueComp.prepare (fs);
    colour.prepare (fs, maxBlock);
    glueMakeSm.reset (fs, 0.05);
    glueMakeSm.setCurrentAndTargetValue ((float) juce::Decibels::decibelsToGain (glueMakeupDb.load()));
    juce::dsp::ProcessSpec spec { fs, (juce::uint32) maxBlock, 1 };
    convMid.prepare (spec);
    convSide.prepare (spec);
    ms.setSize (2, maxBlock);
    dry.setSize (2, maxBlock);
    limiter.prepare (fs, 2);
    dryLen = latency() + 1;
    dryDelay.assign (2, std::vector<float> ((size_t) dryLen, 0.0f));
    dryPos = 0;
    gainSm.reset (fs, 0.05);
    compSm.reset (fs, 0.05);
    gainSm.setCurrentAndTargetValue ((float) juce::Decibels::decibelsToGain (matchGainDb.load() + trimDb.load()));
    compSm.setCurrentAndTargetValue ((float) juce::Decibels::decibelsToGain (outCompDb.load()));
}

void MasterEngine::reset()
{
    convMid.reset(); convSide.reset(); limiter.reset();
    dynComp.reset(); glueComp.reset(); colour.reset();
    for (auto& d : dryDelay) std::fill (d.begin(), d.end(), 0.0f);
}

int MasterEngine::latency() const noexcept { return firLen / 2 + colour.latency() + limiter.latency(); }

void MasterEngine::setMatch (const MatchResult& m)
{
    BandArray zero {};
    convMid.loadImpulseResponse (toBuffer (designMatchFir (m.valid ? m.midDb : zero, fs, firLen)), fs,
                                 juce::dsp::Convolution::Stereo::no, juce::dsp::Convolution::Trim::no,
                                 juce::dsp::Convolution::Normalise::no);
    convSide.loadImpulseResponse (toBuffer (designMatchFir (m.valid ? m.sideDb : zero, fs, firLen)), fs,
                                  juce::dsp::Convolution::Stereo::no, juce::dsp::Convolution::Trim::no,
                                  juce::dsp::Convolution::Normalise::no);
    matchGainDb.store (m.valid ? m.gainDb : 0.0);
    dynThr.store (m.valid ? m.dynThresholdDb : 0.0);
    dynRatio.store (m.valid ? m.dynRatio : 1.0);
    dynKnee.store (m.dynKneeDb);
    if (m.valid) targetLufs.store (m.targetLufs);
}

void MasterEngine::clearMatch() { setMatch (MatchResult {}); }

void MasterEngine::process (juce::AudioBuffer<float>& buf) noexcept
{
    const int n = buf.getNumSamples();
    if (buf.getNumChannels() < 2 || n > maxBlock) return;
    float* L = buf.getWritePointer (0);
    float* R = buf.getWritePointer (1);

    // dry path, delayed by the full latency (for loudness-matched A/B)
    float* dl = dry.getWritePointer (0);
    float* dr = dry.getWritePointer (1);
    for (int i = 0; i < n; ++i)
    {
        dryDelay[0][(size_t) dryPos] = L[i];
        dryDelay[1][(size_t) dryPos] = R[i];
        const int rp = (dryPos + 1) % dryLen;
        dl[i] = dryDelay[0][(size_t) rp];
        dr[i] = dryDelay[1][(size_t) rp];
        dryPos = (dryPos + 1) % dryLen;
    }

    float* M = ms.getWritePointer (0);
    float* S = ms.getWritePointer (1);
    for (int i = 0; i < n; ++i)
    {
        M[i] = 0.5f * (L[i] + R[i]);
        S[i] = 0.5f * (L[i] - R[i]);
    }
    {
        juce::dsp::AudioBlock<float> bm (&M, 1, (size_t) n), bs (&S, 1, (size_t) n);
        convMid.process (juce::dsp::ProcessContextReplacing<float> (bm));
        convSide.process (juce::dsp::ProcessContextReplacing<float> (bs));
    }
    for (int i = 0; i < n; ++i)
    {
        L[i] = M[i] + S[i];
        R[i] = M[i] - S[i];
    }
    // dynamics match: slow, follows the song's sections (pre-gain level domain)
    dynComp.process (L, R, n, { dynThr.load(), dynRatio.load(), dynKnee.load(), 20.0, 250.0, 200.0 });
    dynGr.store (dynComp.lastGainReductionDb());
    gainSm.setTargetValue ((float) juce::Decibels::decibelsToGain (matchGainDb.load() + trimDb.load()));
    for (int i = 0; i < n; ++i)
    {
        const float g = gainSm.getNextValue();
        L[i] *= g;
        R[i] *= g;
    }
    // glue: gentle 2:1 bus compression relative to the output target, with predicted makeup
    {
        const double ga = glueAmt.load();
        Compressor::Settings gs { targetLufs.load() + trimDb.load() + glueThresholdRelDb (ga), ga > 0.0 ? kGlueRatio : 1.0,
                                  kGlueKneeDb, 30.0, 200.0, 5.0 };
        glueComp.process (L, R, n, gs);
        glueGr.store (glueComp.lastGainReductionDb());
        glueMakeSm.setTargetValue ((float) juce::Decibels::decibelsToGain (ga > 0.0 ? glueMakeupDb.load() : 0.0));
        if (glueMakeSm.isSmoothing() || glueMakeSm.getTargetValue() != 1.0f)
            for (int i = 0; i < n; ++i) { const float g = glueMakeSm.getNextValue(); L[i] *= g; R[i] *= g; }
    }
    colour.process (L, R, n, satAmt.load(), exAmt.load(), exHz.load());
    limiter.setCeilingDb (ceilingDb.load());
    float* chans[2] = { L, R };
    limiter.process (chans, n);

    compSm.setTargetValue ((float) juce::Decibels::decibelsToGain (outCompDb.load()));
    if (abBypass.load())
    {
        compSm.skip (n);
        std::copy (dl, dl + n, L);
        std::copy (dr, dr + n, R);
    }
    else
        for (int i = 0; i < n; ++i)
        {
            const float g = compSm.getNextValue();   // <= 1 in use: only ever turns the processed signal down
            L[i] *= g;
            R[i] *= g;
        }
}
} // namespace tk::master
