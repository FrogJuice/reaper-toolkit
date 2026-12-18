#pragma once
// Streaming analysis core v1 (C++). Implements shared/spec/analysis-core-v1.md.
//
// Real-time use: construct/prepare() off the audio thread; process() never allocates or locks;
// computeStats() allocates and must be called off the audio thread on a quiescent analyzer
// (plugins snapshot/copy first). No JUCE dependency.

#include <array>
#include <complex>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace tk::analysis
{
constexpr int kCoreVersion = 1;
constexpr int kNumBands = 61;     // k = -34..26
constexpr int kBandKMin = -34;
const std::array<double, kNumBands>& bandCenters();

using Opt = std::optional<double>;

struct TrackStats
{
    double sampleRate = 0;
    int channels = 0;
    int64_t samples = 0;
    // loudness
    Opt integratedLufs, lraLu, maxMomentaryLufs, maxShortTermLufs;
    std::array<Opt, 7> shortTermPercentiles {}; // p5,p10,p25,p50,p75,p90,p95
    std::array<int64_t, 70> shortTermHistogram {};
    // peaks
    Opt samplePeakDbfs, truePeakDbtp, rmsDbfs, crestDb, plrDb;
    // spectrum
    std::array<Opt, kNumBands> powerDb {}, stdDb {}, width {};
    std::array<bool, kNumBands> available {};
    int64_t frames = 0;

    // sourceJson: a JSON object literal for the "source" field, e.g. {"kind":"file","path":"..."}
    std::string toJson (const std::string& sourceJson = "{\"kind\":\"file\"}") const;
};

class LoudnessHistogram
{
public:
    static constexpr double kLo = -70.0, kStep = 0.01;
    static constexpr int kBins = 8000;
    LoudnessHistogram();
    void add (double z) noexcept;
    Opt percentile (double p, double gateCentreAbove = -1e300) const;
    double centre (int i) const noexcept { return kLo + (i + 0.5) * kStep; }
    std::vector<int64_t> count;
    std::vector<double> sumz;
    double maxL = -1e300;
    int64_t total = 0;
};

class StreamingAnalyzer
{
public:
    StreamingAnalyzer (double sampleRate, int numChannels); // allocates
    void reset();                                          // allocation-free
    void process (const float* const* channels, int numSamples) noexcept;
    TrackStats computeStats() const;                        // allocates

    int fftSize() const noexcept { return N; }

private:
    void processLoudness (const float* const* x, int n) noexcept;
    void processTruePeak (const float* const* x, int n) noexcept;
    void processSpectrum (const float* const* x, int n) noexcept;
    void analyzeFrame() noexcept;

    double fs;
    int C;
    // --- loudness
    struct Biquad { double b0, b1, b2, a1, a2; };
    std::array<Biquad, 2> kw {};
    std::array<std::array<double, 4>, 2> kwState {}; // [ch][stage*2 + k] DF2T states
    int S = 0, subPos = 0;
    double subAcc = 0;
    std::array<double, 30> subs {};
    int subCount = 0, subHead = 0;
    LoudnessHistogram hm, hs;
    // --- peaks
    int64_t samples = 0;
    double sumSq = 0, peak = 0, tp = 0;
    std::array<std::array<double, 24>, 4> tpTaps {};   // [phase][tap]
    std::array<std::array<double, 32>, 2> tpHist {};   // circular (pow2), newest at tpPos
    int tpPos = 0;
    // --- spectrum
    int N = 0, H = 0, fill = 0;
    std::vector<double> win, pscale;
    std::array<std::vector<double>, 2> buf;
    std::vector<std::complex<double>> fftBuf, twiddle;
    std::vector<int> bitrev;
    struct BandW { int first = 0; std::vector<double> w; };
    std::vector<BandW> bandW;
    std::vector<double> binPM, binPS;
    int64_t frames = 0;
    std::array<double, kNumBands> sumM {}, sumS {}, wMean {}, wM2 {};
};

// Kaiser-windowed sinc prototype per spec section 3 (exposed for tests).
std::array<std::array<double, 24>, 4> truePeakTaps();
} // namespace tk::analysis
