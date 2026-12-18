#pragma once
// MASTER v1 DSP core: profile-matching mastering (Matchering-style approach, independent implementation).
//
//   input -> M/S split -> linear-phase match EQ (mid FIR, side FIR) -> M/S join -> dynamics match (compressor)
//         -> gain -> glue compressor -> [4x oversampled: saturation -> exciter] -> true-peak limiter
//
// The match is computed from tk.track_stats of the input (learned while playing) and a tk.profile:
//   * per-band level relative to integrated loudness  -> EQ (confidence-weighted, smoothed, clamped)
//   * per-band side/(mid+side) power ratio            -> separate mid/side gains (no bass widening)
//   * integrated loudness                             -> gain (predicted EQ loudness change removed,
//                                                        then a measured "refine" trim)
//   * short-term loudness spread (p95 - p10)          -> dynamics-match compressor (threshold at the input's p50)
//   * true-peak ceiling                               -> lookahead limiter with 4x oversampled detection
// Glue, saturation and exciter are not matched: they are tunable colour, off by default.
// No GUI code here: shared by the plugin and the offline render tool.

#include <juce_dsp/juce_dsp.h>
#include "tk_analysis.h"

#include <array>
#include <atomic>
#include <cmath>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace tk::master
{
constexpr int kBands = tk::analysis::kNumBands;
using BandArray = std::array<double, kBands>;

struct Profile
{
    juce::String name, path;
    BandArray relDb {}, confidence {}, width {};
    std::array<bool, kBands> hasRel {}, hasWidth {};
    double targetLufs = -9.0;
    double truePeakMean = -1.0;
    // short-term loudness percentiles relative to integrated (means over the profile's tracks); NaN if absent
    double stP10 = std::nan (""), stP50 = std::nan (""), stP95 = std::nan ("");
    double lraMean = std::nan ("");
    bool valid = false;
};

Profile loadProfile (const juce::File& f, juce::String* error = nullptr);
// tk.track_stats v1 JSON (e.g. GLUE's full-mix analysis in the sidecar's "mix_stats") -> TrackStats.
std::optional<tk::analysis::TrackStats> trackStatsFromJson (const juce::var& v, juce::String* error = nullptr);
juce::File profilesDirectory();                  // from TK_CONFIG or %APPDATA%/ReaperToolkit/config.json
juce::Array<juce::File> listProfiles();          // *.profile.json, sorted by file name

struct MatchSettings
{
    double eqAmount = 1.0;      // 0..1
    double widthAmount = 1.0;   // 0..1
    double maxBoostDb = 12.0, maxCutDb = 12.0, maxSideDb = 6.0;
    double monoBelowHz = 120.0; // never widen below this
    double dynAmount = 1.0;     // 0..1: how far the dynamics compressor moves the loudness spread toward the profile
    double maxRatio = 4.0;
};

// Static curve of a soft-knee downward compressor: gain change in dB (<= 0) for a level x (dB).
double compressorGainDb (double x, double thresholdDb, double ratio, double kneeDb) noexcept;
// Loudness change (dB) predicted from a 1-LU short-term histogram over [-70, 0) LUFS when every level L
// (shifted by offsetDb) gets compressorGainDb (L + offsetDb, ...). 0 if the histogram is empty.
double predictLoudnessDeltaDb (const std::array<int64_t, 70>& hist, double offsetDb,
                               double thresholdDb, double ratio, double kneeDb);

struct MatchResult
{
    BandArray midDb {}, sideDb {};   // per band gains applied to mid / side
    double inputLufs = 0, targetLufs = 0, eqLoudnessDeltaDb = 0, gainDb = 0;
    double spectralErrorBeforeDb = 0;  // RMS band error vs profile (confident bands 30 Hz..16 kHz)
    // dynamics match (pre-gain domain: thresholds are absolute K-weighted levels of the EQ'd signal)
    double dynThresholdDb = 0, dynRatio = 1.0, dynKneeDb = 6.0, dynLoudnessDeltaDb = 0;
    double inputSpreadLu = 0, profileSpreadLu = 0;      // short-term p95 - p10
    std::array<int64_t, 70> stHist {};                  // input short-term histogram (for makeup predictions)
    bool valid = false;
};

// Glue compressor threshold for a glue amount 0..1, relative to the output target loudness.
double glueThresholdRelDb (double amount) noexcept;
constexpr double kGlueRatio = 2.0, kGlueKneeDb = 6.0;
// Predicted loudness change of the glue compressor on the matched signal (dB, <= 0).
double predictGlueDeltaDb (const MatchResult& m, double amount);

MatchResult computeMatch (const tk::analysis::TrackStats& in, const Profile& p, const MatchSettings& s);

// RMS of (band rel level - profile rel level) over bands 30 Hz..16 kHz with profile confidence >= 0.5.
double spectralErrorDb (const tk::analysis::TrackStats& s, const Profile& p);
// Same for width (absolute difference of side ratio), for reports.
double widthErrorRms (const tk::analysis::TrackStats& s, const Profile& p);

// Linear-phase FIR (length n, delay n/2) whose magnitude follows bandDb, interpolated over log frequency.
std::vector<float> designMatchFir (const BandArray& bandDb, double fs, int n);
int firLengthFor (double fs);    // 2^ceil(log2(0.17 * fs)) : 8192 at 44.1/48 kHz

double kWeightPower (double f, double fs);   // |K(f)|^2 of the BS.1770 pre-filter

// Lookahead true-peak limiter. Stereo-linked. Allocation-free after prepare().
class TruePeakLimiter
{
public:
    void prepare (double fs, int channels);
    void reset();
    void setCeilingDb (double db) noexcept { ceiling = std::pow (10.0, (db - kMarginDb) / 20.0); }
    void process (float* const* ch, int n) noexcept;
    int latency() const noexcept { return L + kTpDelay; }
    double lastGainReductionDb() const noexcept { return grDb; }

    static constexpr double kMarginDb = 0.03;
    static constexpr int kTpDelay = 12;   // group delay of the 96-tap 4x interpolator at base rate

private:
    int C = 2, L = 96;
    double ceiling = 1.0, relCoef = 0.0, grDb = 0.0;
    std::array<std::array<double, 24>, 4> taps {};
    std::vector<std::vector<double>> hist;   // [ch][32] interpolator history (circular)
    int hpos = 0;
    std::vector<std::vector<float>> delay;   // [ch][D] audio delay line
    int dpos = 0, D = 0;
    // sliding min of required gain over L+1 samples (monotonic deque in fixed arrays)
    std::vector<double> dqVal; std::vector<long long> dqIdx; int dqHead = 0, dqTail = 0, dqCap = 0;
    long long t = 0;
    double rel = 1.0, prevPk = 0.0;
    std::vector<double> boxBuf; int boxPos = 0; double boxSum = 0; int boxCount = 0;
};

// Stereo-linked feed-forward compressor with a K-weighted (BS.1770) mean-square detector, so thresholds are in
// LUFS-like units. Soft knee. No lookahead (no latency). Allocation-free after prepare().
class Compressor
{
public:
    struct Settings { double thresholdDb = 0, ratio = 1, kneeDb = 6, attackMs = 30, releaseMs = 300, detectorMs = 300; };
    void prepare (double fs);
    void reset();
    void process (float* L, float* R, int n, const Settings& s) noexcept;   // ratio <= 1: passes audio untouched
    double lastGainReductionDb() const noexcept { return grDb; }

private:
    struct Biquad { double b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0; double z1[2] {}, z2[2] {}; double run (double x, int c) noexcept; };
    double fs = 48000, ms = 0, gDb = 0, grDb = 0;
    Biquad shelf, hp;
};

// Saturation + exciter, run 4x oversampled. Amounts 0..1; both 0 = exact pass-through (delayed to keep latency).
class Colour
{
public:
    void prepare (double fs, int maxBlock);
    void reset();
    int latency() const noexcept { return osLatency; }
    void process (float* L, float* R, int n, double satAmount, double exciteAmount, double exciteHz) noexcept;

private:
    struct Biquad { double b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0; double z1[2] {}, z2[2] {}; double run (double x, int c) noexcept; };
    static void highpass (Biquad& f, double fc, double fs);
    std::unique_ptr<juce::dsp::Oversampling<float>> os;
    double fs = 48000, osFs = 192000, lastExciteHz = -1;
    int osLatency = 0;
    Biquad exHp1, exHp2, dcBlock;
    juce::SmoothedValue<float> wetSm, satSm, exSm;
    std::vector<std::vector<float>> dly; int dpos = 0;
    juce::AudioBuffer<float> wetBuf;
};

// Full processing chain with state that the plugin swaps from the message thread.
class MasterEngine
{
public:
    MasterEngine();
    void prepare (double fs, int maxBlock);                 // allocates
    // Same, with a match installed before the convolvers are prepared (active immediately; offline use).
    void prepareWith (double fs, int maxBlock, const MatchResult* initial);
    void reset();
    void process (juce::AudioBuffer<float>& buf) noexcept;   // audio thread
    int latency() const noexcept;

    // message thread: install a match (loads FIRs; JUCE swaps them in on the audio thread)
    void setMatch (const MatchResult& m);
    void clearMatch();

    // parameters (atomic, smoothed)
    void setCeilingDb (double db) { ceilingDb.store (db); }
    void setTrimDb (double db) { trimDb.store (db); }
    void setBypass (bool b) { abBypass.store (b); }          // A/B: delay-compensated dry at its own level
    void setOutputCompDb (double db) { outCompDb.store (db); } // level-match: processed turned down to the dry loudness
    void setGlue (double amount, double makeupDb) { glueAmt.store (amount); glueMakeupDb.store (makeupDb); }
    void setSaturation (double amount) { satAmt.store (amount); }
    void setExciter (double amount, double hz) { exAmt.store (amount); exHz.store (hz); }
    double gainReductionDb() const { return limiter.lastGainReductionDb(); }
    double dynGainReductionDb() const { return dynGr.load(); }
    double glueGainReductionDb() const { return glueGr.load(); }

    double sampleRate() const { return fs; }

private:
    double fs = 48000;
    int firLen = 8192, maxBlock = 512;
    juce::dsp::Convolution convMid { juce::dsp::Convolution::NonUniform { 1024 } };
    juce::dsp::Convolution convSide { juce::dsp::Convolution::NonUniform { 1024 } };
    juce::AudioBuffer<float> ms, dry;
    std::vector<std::vector<float>> dryDelay; int dryPos = 0, dryLen = 0;
    TruePeakLimiter limiter;
    Compressor dynComp, glueComp;
    Colour colour;
    std::atomic<double> dynThr { 0.0 }, dynRatio { 1.0 }, dynKnee { 6.0 }, targetLufs { -9.0 };
    std::atomic<double> glueAmt { 0.0 }, glueMakeupDb { 0.0 }, satAmt { 0.0 }, exAmt { 0.0 }, exHz { 5000.0 };
    std::atomic<double> dynGr { 0.0 }, glueGr { 0.0 };
    juce::SmoothedValue<float> glueMakeSm;
    std::atomic<double> ceilingDb { -1.0 }, trimDb { 0.0 }, matchGainDb { 0.0 }, outCompDb { 0.0 };
    std::atomic<bool> abBypass { false };
    juce::SmoothedValue<float> gainSm, compSm;
};
} // namespace tk::master
