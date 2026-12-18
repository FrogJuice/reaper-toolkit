#pragma once
// FLAG v1 analysis core (audio): monophonic pitch tracking + onset detection + note segmentation.
// No JUCE, no threads, no REAPER: the plugin runs it on a worker thread, tk_flag_cli runs it offline.
// Spec: shared/spec/flag-v1.md.
//
// Pitch: YIN difference function (FFT-based), cumulative-mean normalisation, and pYIN's first stage
// (threshold drawn from a Beta prior -> probability per dip, voicing probability = total mass).
// pYIN's second stage (HMM/Viterbi over pitch states) is NOT implemented; notes are segmented by
// a deterministic rule set instead (see segmentation in FlagCore.cpp).
// Onsets: energy envelope (~1.3 ms blocks, 4 ms smoothing), rise-over-background trigger, onset time
// interpolated at 20% of the rise.

#include <complex>
#include <cstdint>
#include <deque>
#include <string>
#include <vector>

namespace tk::flag
{
constexpr int kCoreVersion = 1;

// Host position at the first sample of a chunk.
struct HostPos
{
    bool playing = false;  // transport playing/recording/rendering; chunks with playing=false are ignored
    bool hasPpq = false;   // host supplied PPQ + tempo
    double timeSec = 0;    // project time
    double ppq = 0;        // quarter notes from project start
    double bpm = 120;
};

struct Settings
{
    double fMin = 50, fMax = 1100;  // pitch search range (Hz)
    double a4 = 440;                // tuning reference for NoteEvent::midi (keep 440; retune in buildFlags)
    double onsetRiseDb = 9;         // energy rise over the preceding 8-32 ms that triggers an onset
    double gateDb = -55;            // frames/onsets quieter than this (dBFS) are ignored
};

// A segmented note (pitch candidate). Times are project seconds.
struct NoteEvent
{
    double t0 = 0, t1 = 0;
    double ppq0 = 0, bpm = 120;
    bool hasGrid = false;
    double midi = 0;          // median pitch (fractional MIDI number)
    int nearest = 0;          // nearest equal-tempered note
    double cents = 0;         // signed deviation from `nearest` (+ = sharp)
    double spreadCents = 0;   // median absolute deviation over the stable part (vibrato/instability)
    double aperiodicity = 0;  // median YIN d' (0 = perfectly periodic)
    bool poly = false;        // looks polyphonic -> low confidence
    bool percussive = false;  // level falls fast (drum tone / short pluck) -> lower confidence
    double decayDbPerS = 0;   // level slope over the stable part
    double confidence = 0;
    int segment = 0;          // analysis segment (one contiguous playback pass)
};

struct OnsetEvent
{
    double t = 0;             // project seconds
    double ppq = 0, bpm = 120;
    bool hasGrid = false;
    double strengthDb = 0;    // rise over background
    bool fromPitch = false;   // found from a pitch change (legato), not an energy rise: less precise
    bool poly = false;        // surrounding material looks polyphonic
    double confidence = 0;
    int segment = 0;
};

// A project-time range that has been analysed in `segment` (used to replace older passes).
struct Coverage { int segment = 0; double t0 = 0, t1 = 0; };

class Analyzer
{
public:
    Analyzer (double sampleRate, Settings s = {});   // allocates

    // Feed a chunk of mono samples. pos is the host position at the chunk's first sample.
    // A gap in project time (seek, loop, dropped audio) or playing=false ends the current segment.
    void process (const float* mono, int n, const HostPos& pos);
    void flush();  // end the current segment (transport stopped)

    std::vector<NoteEvent> takeNotes();
    std::vector<OnsetEvent> takeOnsets();
    std::vector<Coverage> takeCoverage();

    // Live readouts (worker thread; copy out under the owner's lock)
    double lastF0 = 0, lastProb = 0, polyEstimate = 0;
    int64_t framesAnalysed = 0;
    double sampleRate() const noexcept { return fs; }
    bool isActive() const noexcept { return active; }  // inside a playback segment

private:
    struct Frame { int64_t centre; double midi, prob, dprime, levelDb; bool voiced; };
    struct TimeRec { int64_t start; HostPos pos; };

    void startSegment (const HostPos& pos);
    void endSegment();
    void pushSample (float x);
    void analyseFrame (int64_t start);
    void envelopeBlock (int64_t blockIndex);
    void emitOnset (int64_t sampleAbs, double strengthDb, bool fromPitch = false);
    void segmentFrames (bool final);
    void consumeFrame (const Frame& f);
    void finishNote();
    bool mapTime (double sampleAbs, double& t, double& ppq, double& bpm, bool& hasGrid) const;
    void fft (std::vector<std::complex<double>>& a, bool inverse) const;

    Settings set;
    double fs;
    int W, M, H, tauMin, tauMax, B;
    // sample history (absolute sample index within the segment)
    std::vector<float> ring;
    int64_t ringMask, absN = 0;
    int64_t nextFrameStart = 0, nextBlock = 0;
    // FFT
    std::vector<std::complex<double>> fbuf, cbuf;
    std::vector<std::complex<double>> twiddle;
    std::vector<int> bitrev;
    std::vector<double> dbuf, prefix;
    std::vector<double> betaCdf;  // Beta prior CDF on [0,1], 1001 points
    // envelope / onset detector
    std::vector<double> blockPw[2], smPw[2];  // rings of blocks: [0] full band, [1] pre-emphasised (HF)
    int64_t blockMask;
    int64_t lastOnsetBlock = -1000000, pendingTrig = -1;
    double pendingBg = 0;
    int pendingCh = 0;
    std::deque<int64_t> onsetSamples;   // onsets not yet consumed by segmentation (absolute samples)
    int64_t envDoneSample = 0;           // envelope analysed up to here (minus lookahead)
    // frames waiting for segmentation
    std::deque<Frame> pendingFrames;
    // current note
    std::vector<Frame> noteFrames;
    int64_t noteStart = -1;
    int64_t lastOnset = -1;   // onset that may start the next note (absolute sample), -1 = none
    int64_t lastEnergyOnset = -1;
    int64_t notePitchOnset = -1;  // pitch-change onset of the current note, emitted if the note is confirmed
    int gapFrames = 0;
    std::vector<Frame> breakCand;
    // polyphony estimate (recent loud frames)
    std::deque<int> polyHist;  // 1 = poly-like, 0 = mono-like
    int polyCount = 0;
    double prevFrameMidi = -100;
    // timeline
    std::deque<TimeRec> timeline;
    bool active = false;
    double expectTime = 0;
    int segment = 0;
    double segT0 = 0, segT1 = 0;
    // output
    std::vector<NoteEvent> notesOut;
    std::vector<OnsetEvent> onsetsOut;
    std::vector<Coverage> coverOut;
};

// ---------- flag building (shared by plugin and CLI so both apply identical rules)
enum class FlagType { pitch = 0, timing = 1 };

struct FilterSettings
{
    double pitchCents = 20;  // flag |deviation| > this
    double timingMs = 15;
    double minConfidence = 0.5;
    double a4 = 440;            // tuning reference; notes are re-evaluated against it (analysis runs at 440)
    double gridPerQuarter = 4;  // 1 = 1/4, 2 = 1/8, 4 = 1/16, 8 = 1/32, 3 = 1/8T, 6 = 1/16T
    bool showLowConfidence = false;
};

struct Flag
{
    FlagType type = FlagType::pitch;
    double t0 = 0, t1 = 0;
    double value = 0;       // cents or ms, signed (+ = sharp / late)
    double confidence = 0;
    bool poly = false;
    bool lowConfidence = false;
    int note = 0;           // expected note (pitch flags)
    double gridPpq = 0;     // nearest grid line (timing flags); note start PPQ (pitch flags)
    double bpm = 0;
    int index = -1;         // index into the notes (pitch) or onsets (timing) vector passed to buildFlags
};

// Timing deviation of an onset from the nearest grid line, in ms. Returns false if no grid.
bool gridDeviationMs (double ppq, double bpm, double gridPerQuarter, double& devMs, double& gridPpq);

std::vector<Flag> buildFlags (const std::vector<NoteEvent>&, const std::vector<OnsetEvent>&, const FilterSettings&);

std::string noteName (int midi);  // e.g. 69 -> "A4"
} // namespace tk::flag
