#include "FlagCore.h"

#include <algorithm>
#include <atomic>
#include <cmath>

namespace tk::flag
{
namespace
{
constexpr double kPi = 3.14159265358979323846;
std::atomic<int> gSegmentCounter { 0 };  // unique per process, so passes never share an id

double median (std::vector<double> v)
{
    if (v.empty()) return 0;
    const size_t m = v.size() / 2;
    std::nth_element (v.begin(), v.begin() + (long) m, v.end());
    double hi = v[m];
    if (v.size() % 2) return hi;
    double lo = *std::max_element (v.begin(), v.begin() + (long) m);
    return 0.5 * (lo + hi);
}

double clamp01 (double x) { return std::min (1.0, std::max (0.0, x)); }
} // namespace

// Thresholds that classify a loud frame for the polyphony estimate (tuned on synthetic material,
// see docs/step5-report.md): d' below kMonoDp = clearly periodic, kMonoDp..kNoiseDp = "something
// periodic but not one clean source" (chords, dense mixes), above = noise-like (ignored).
static constexpr double kMonoDp = 0.15, kNoiseDp = 0.55, kPolyNoteDp = 0.2;
// Onset time = where the smoothed power has risen by this fraction of (peak - background).
static constexpr double kOnsetFrac = 0.05;
// Notes whose level falls faster than this (dB/s) over their stable part are treated as percussive
// (drum tones, very short plucks): pitch confidence x kPercFactor.
static constexpr double kPercSlopeDb = -40.0, kPercFactor = 0.4;
// Pitch-change onsets (legato): time offset of the first new-pitch frame, and their confidence.
static constexpr double kPitchOnsetLagW = 0.63, kPitchOnsetConf = 0.55;  // lag in units of W (13.5 ms at 48 kHz, measured)

Analyzer::Analyzer (double sampleRate, Settings s) : set (s), fs (sampleRate)
{
    tauMax = (int) std::ceil (fs / set.fMin);
    tauMin = std::max (2, (int) std::floor (fs / set.fMax));
    W = 1;
    while (W < tauMax) W <<= 1;
    M = 2 * W;
    H = W / 4;
    B = std::max (16, (int) std::lround (fs / 750.0));

    int64_t rs = 1;
    while (rs < 8 * (int64_t) M) rs <<= 1;
    ring.assign ((size_t) rs, 0.0f);
    ringMask = rs - 1;

    fbuf.resize ((size_t) M);
    cbuf.resize ((size_t) M);
    twiddle.resize ((size_t) M / 2);
    for (int k = 0; k < M / 2; ++k)
        twiddle[(size_t) k] = std::polar (1.0, -2.0 * kPi * k / M);
    bitrev.resize ((size_t) M);
    int bits = 0;
    while ((1 << bits) < M) ++bits;
    for (int i = 0; i < M; ++i)
    {
        int r = 0;
        for (int b = 0; b < bits; ++b) if (i & (1 << b)) r |= 1 << (bits - 1 - b);
        bitrev[(size_t) i] = r;
    }
    dbuf.assign ((size_t) tauMax + 2, 0.0);
    prefix.assign ((size_t) (W + tauMax + 1), 0.0);

    // Beta(2, 11.33) prior over the YIN threshold (mean 0.15), as in pYIN.
    const double a = 2.0, b = 34.0 / 3.0;
    betaCdf.assign (1001, 0.0);
    double acc = 0;
    for (int i = 1; i <= 1000; ++i)
    {
        const double x = (i - 0.5) / 1000.0;
        acc += std::pow (x, a - 1) * std::pow (1 - x, b - 1);
        betaCdf[(size_t) i] = acc;
    }
    for (auto& v : betaCdf) v /= acc;

    int64_t bs = 1;
    while (bs < (int64_t) (fs * 6 / B)) bs <<= 1;
    for (int ch = 0; ch < 2; ++ch)
    {
        blockPw[ch].assign ((size_t) bs, 0.0);
        smPw[ch].assign ((size_t) bs, 0.0);
    }
    blockMask = bs - 1;
}

void Analyzer::fft (std::vector<std::complex<double>>& a, bool inverse) const
{
    for (int i = 0; i < M; ++i)
        if (i < bitrev[(size_t) i]) std::swap (a[(size_t) i], a[(size_t) bitrev[(size_t) i]]);
    for (int len = 2; len <= M; len <<= 1)
    {
        const int half = len / 2, step = M / len;
        for (int s = 0; s < M; s += len)
            for (int k = 0; k < half; ++k)
            {
                auto w = twiddle[(size_t) (k * step)];
                if (inverse) w = std::conj (w);
                const auto t = w * a[(size_t) (s + k + half)];
                const auto u = a[(size_t) (s + k)];
                a[(size_t) (s + k)] = u + t;
                a[(size_t) (s + k + half)] = u - t;
            }
    }
}

void Analyzer::startSegment (const HostPos& pos)
{
    segment = ++gSegmentCounter;
    active = true;
    absN = 0;
    nextFrameStart = 0;
    nextBlock = 0;
    std::fill (ring.begin(), ring.end(), 0.0f);
    for (int ch = 0; ch < 2; ++ch)
    {
        std::fill (blockPw[ch].begin(), blockPw[ch].end(), 0.0);
        std::fill (smPw[ch].begin(), smPw[ch].end(), 0.0);
    }
    lastOnsetBlock = -1000000;
    pendingTrig = -1;
    onsetSamples.clear();
    envDoneSample = 0;
    pendingFrames.clear();
    noteFrames.clear();
    breakCand.clear();
    noteStart = -1;
    lastOnset = -1;
    lastEnergyOnset = -1;
    notePitchOnset = -1;
    gapFrames = 0;
    polyHist.clear();
    polyCount = 0;
    prevFrameMidi = -100;
    polyEstimate = 0;
    timeline.clear();
    segT0 = segT1 = pos.timeSec;
}

void Analyzer::endSegment()
{
    if (! active) return;
    pendingTrig = -1;            // an onset still waiting for its lookahead is dropped
    envDoneSample = absN;
    segmentFrames (true);
    finishNote();
    coverOut.push_back ({ segment, segT0, segT1 });
    active = false;
}

void Analyzer::flush() { endSegment(); }

void Analyzer::process (const float* x, int n, const HostPos& pos)
{
    if (! pos.playing)
    {
        endSegment();
        return;
    }
    if (active && std::abs (pos.timeSec - expectTime) > 0.003)
        endSegment();
    if (! active)
        startSegment (pos);

    timeline.push_back ({ absN, pos });
    while (timeline.size() > 2 && timeline[1].start < absN - (int64_t) (fs * 30))
        timeline.pop_front();

    for (int i = 0; i < n; ++i)
        pushSample (x[i]);
    expectTime = pos.timeSec + n / fs;
    segT1 = expectTime;
    segmentFrames (false);
}

void Analyzer::pushSample (float x)
{
    ring[(size_t) (absN & ringMask)] = x;
    ++absN;
    if (absN % B == 0)
        envelopeBlock (absN / B - 1);
    while (absN >= nextFrameStart + W + tauMax)
    {
        analyseFrame (nextFrameStart);
        nextFrameStart += H;
    }
}

// ---------------- onsets
void Analyzer::envelopeBlock (int64_t k)
{
    // Two envelopes: full band, and pre-emphasised (x[n] - x[n-1], +6 dB/octave) so a hi-hat or pick
    // attack on top of a loud low-frequency tail still shows a clear rise.
    double s0 = 0, s1 = 0;
    for (int64_t j = k * B; j < (k + 1) * B; ++j)
    {
        const double v = ring[(size_t) (j & ringMask)];
        const double p = j > 0 ? (double) ring[(size_t) ((j - 1) & ringMask)] : 0.0;
        s0 += v * v;
        s1 += (v - p) * (v - p);
    }
    const double pw[2] = { s0 / B, s1 / B };
    auto bp = [&] (int ch, int64_t i) { return i < 0 ? 0.0 : blockPw[ch][(size_t) (i & blockMask)]; };
    auto sp = [&] (int ch, int64_t i) { return i < 0 ? 0.0 : smPw[ch][(size_t) (i & blockMask)]; };
    double L[2];
    for (int ch = 0; ch < 2; ++ch)
    {
        blockPw[ch][(size_t) (k & blockMask)] = pw[ch];
        const double sm = (pw[ch] + bp (ch, k - 1) + bp (ch, k - 2)) / 3.0;
        smPw[ch][(size_t) (k & blockMask)] = sm;
        L[ch] = 10 * std::log10 (sm + 1e-20);
    }

    const int look = (int) std::ceil (0.016 * fs / B);
    const int bgFrom = (int) std::ceil (0.020 * fs / B), bgTo = (int) std::ceil (0.004 * fs / B);
    const int refr = (int) std::ceil (0.03 * fs / B);

    if (pendingTrig < 0 && k >= bgFrom && (double) k * B > 0.04 * fs && k - lastOnsetBlock > refr
        && std::max (L[0], L[1] - 3) >= set.gateDb)
    {
        double bestRise = -1e9;
        int bestCh = -1;
        double bestBg = 0;
        for (int ch = 0; ch < 2; ++ch)
        {
            // Background = MEAN power 4-20 ms earlier. (The minimum is fooled by the ripple of low notes,
            // whose period is longer than the 4 ms smoothing window.)
            double bg = 0;
            for (int64_t j = k - bgFrom; j <= k - bgTo; ++j) bg += sp (ch, j);
            bg /= (double) (bgFrom - bgTo + 1);
            const double rise = L[ch] - 10 * std::log10 (bg + 1e-20);
            if (rise >= set.onsetRiseDb && rise > bestRise) { bestRise = rise; bestCh = ch; bestBg = bg; }
        }
        if (bestCh >= 0)
        {
            pendingTrig = k;
            pendingBg = bestBg;
            pendingCh = bestCh;
        }
    }
    if (pendingTrig >= 0 && k >= pendingTrig + look)
    {
        const int ch = pendingCh;
        double peak = 0;
        for (int64_t j = pendingTrig; j <= k; ++j) peak = std::max (peak, sp (ch, j));
        const double thr = pendingBg + kOnsetFrac * (peak - pendingBg);
        int64_t j = pendingTrig - bgTo + 1;
        while (j < k && sp (ch, j) < thr) ++j;
        const double prev = sp (ch, j - 1), cur = sp (ch, j);
        const double frac = cur > prev ? std::clamp ((thr - prev) / (cur - prev), 0.0, 1.0) : 0.0;
        // smPw[j] averages blocks j-2..j, i.e. a 3-block window ending at (j+1)*B. For a step at t0 that
        // average reaches kOnsetFrac of the rise when the window end is t0 + 3*kOnsetFrac*B.
        const double windowEnd = (j + frac) * B;
        emitOnset ((int64_t) std::llround (windowEnd - 3 * kOnsetFrac * B), 10 * std::log10 (peak / (pendingBg + 1e-20)));
        lastOnsetBlock = pendingTrig;
        pendingTrig = -1;
    }
    // Any onset not emitted yet will be later than this (used to delay note segmentation).
    const int64_t pend = pendingTrig >= 0 ? pendingTrig : k - look;
    envDoneSample = std::max<int64_t> (0, (pend - bgTo) * B);
}

void Analyzer::emitOnset (int64_t sampleAbs, double strengthDb, bool fromPitch)
{
    if (! fromPitch) onsetSamples.push_back (sampleAbs);
    OnsetEvent e;
    mapTime ((double) sampleAbs, e.t, e.ppq, e.bpm, e.hasGrid);
    e.strengthDb = strengthDb;
    e.fromPitch = fromPitch;
    e.poly = polyEstimate > 0.5;
    e.confidence = fromPitch ? kPitchOnsetConf
                             : std::clamp (0.6 + 0.4 * (strengthDb - set.onsetRiseDb) / 20.0, 0.6, 1.0);
    if (e.poly) e.confidence = std::min (e.confidence, 0.45);
    e.segment = segment;
    onsetsOut.push_back (e);
}

// ---------------- pitch (YIN difference function via FFT + pYIN-style threshold prior)
void Analyzer::analyseFrame (int64_t start)
{
    const int L = W + tauMax;
    prefix[0] = 0;
    for (int i = 0; i < M; ++i)
    {
        const double v = i < L ? (double) ring[(size_t) ((start + i) & ringMask)] : 0.0;
        if (i < L) prefix[(size_t) i + 1] = prefix[(size_t) i] + v * v;
        fbuf[(size_t) i] = { i < W ? v : 0.0, v };
    }
    fft (fbuf, false);
    // a = first W samples (real part), b = all L samples (imag part). r(tau) = sum_j a_j b_{j+tau}.
    std::vector<std::complex<double>>& z = fbuf;
    auto& c = cbuf;
    for (int k = 0; k < M; ++k)
    {
        const auto zk = z[(size_t) k], zn = std::conj (z[(size_t) ((M - k) % M)]);
        const auto A = 0.5 * (zk + zn);
        const auto Bk = (zk - zn) * std::complex<double> (0, -0.5);
        c[(size_t) k] = std::conj (A) * Bk;
    }
    fft (c, true);

    const double e0 = prefix[(size_t) W];
    const double levelDb = 10 * std::log10 (e0 / W + 1e-20);
    double run = 0;
    dbuf[0] = 1;
    for (int tau = 1; tau <= tauMax; ++tau)
    {
        const double et = prefix[(size_t) (tau + W)] - prefix[(size_t) tau];
        const double d = std::max (0.0, e0 + et - 2 * c[(size_t) tau].real() / M);
        run += d;
        dbuf[(size_t) tau] = run > 0 ? d * tau / run : 1.0;
    }

    auto cdf = [&] (double v) { return betaCdf[(size_t) std::clamp ((int) std::lround (v * 1000), 0, 1000)]; };
    double runMin = 1.0, total = 0, bestMass = 0, globalMin = 1e9;
    int best = -1;
    for (int t = std::max (tauMin, 2); t < tauMax; ++t)
    {
        globalMin = std::min (globalMin, dbuf[(size_t) t]);
        if (! (dbuf[(size_t) t] < dbuf[(size_t) t - 1] && dbuf[(size_t) t] <= dbuf[(size_t) t + 1])) continue;
        const double v = dbuf[(size_t) t];
        if (v < runMin)
        {
            const double mass = cdf (runMin) - cdf (v);
            total += mass;
            if (mass > bestMass) { bestMass = mass; best = t; }
            runMin = v;
        }
    }

    Frame f {};
    f.levelDb = levelDb;
    f.prob = total;
    f.dprime = best > 0 ? dbuf[(size_t) best] : globalMin;
    double tauR = best;
    if (best > 0)
    {
        const double a = dbuf[(size_t) best - 1], b = dbuf[(size_t) best], cc = dbuf[(size_t) best + 1];
        const double den = a - 2 * b + cc;
        if (std::abs (den) > 1e-12) tauR = best + std::clamp (0.5 * (a - cc) / den, -1.0, 1.0);
        f.midi = 69 + 12 * std::log2 (fs / tauR / set.a4);
    }
    f.voiced = best > 0 && f.prob >= 0.5 && levelDb >= set.gateDb;
    f.centre = start + W / 2 + (best > 0 ? best / 2 : 0);
    ++framesAnalysed;
    lastF0 = f.voiced ? fs / tauR : 0;
    lastProb = f.prob;

    // polyphony estimate over the last ~2 s of loud frames
    // A "poly-like" frame has moderate aperiodicity AND the same period as the previous frame (chords are
    // stationary; noise bursts such as snares and hats have moderate d' too but a random best period).
    const double fm = best > 0 ? 69 + 12 * std::log2 (fs / tauR / set.a4) : -100.0;
    const bool stablePeriod = best > 0 && std::abs (fm - prevFrameMidi) < 0.3;
    prevFrameMidi = fm;
    if (levelDb >= set.gateDb + 10 && f.dprime < kNoiseDp && (f.dprime < kMonoDp || stablePeriod))
    {
        const int isPoly = f.dprime >= kMonoDp ? 1 : 0;
        polyHist.push_back (isPoly);
        polyCount += isPoly;
        const size_t maxH = (size_t) (2.0 * fs / H);
        while (polyHist.size() > maxH) { polyCount -= polyHist.front(); polyHist.pop_front(); }
        polyEstimate = polyHist.size() >= 40 ? (double) polyCount / (double) polyHist.size() : 0.0;
    }

    pendingFrames.push_back (f);
}

// ---------------- note segmentation (deterministic; replaces pYIN's HMM)
void Analyzer::segmentFrames (bool final)
{
    while (! pendingFrames.empty() && (final || pendingFrames.front().centre < envDoneSample))
    {
        const Frame f = pendingFrames.front();
        pendingFrames.pop_front();
        // An energy onset inside a note ends it; the next note starts at the onset.
        while (! onsetSamples.empty() && onsetSamples.front() <= f.centre)
        {
            const int64_t o = onsetSamples.front();
            onsetSamples.pop_front();
            if (! noteFrames.empty() && o - noteStart > (int64_t) (0.04 * fs))
                finishNote();
            breakCand.clear();
            lastOnset = o;
            lastEnergyOnset = o;
        }
        consumeFrame (f);
    }
    if (final)
    {
        while (! onsetSamples.empty()) onsetSamples.pop_front();
    }
}

void Analyzer::consumeFrame (const Frame& f)
{
    auto startNote = [&] (int64_t firstCentre)
    {
        const int64_t guess = firstCentre - H / 2;
        noteStart = (lastOnset >= 0 && firstCentre - lastOnset >= 0 && firstCentre - lastOnset < (int64_t) (0.08 * fs)) ? lastOnset : guess;
    };
    if (! f.voiced)
    {
        breakCand.clear();
        if (! noteFrames.empty() && ++gapFrames >= 4)
            finishNote();
        return;
    }
    gapFrames = 0;
    if (noteFrames.empty())
    {
        startNote (f.centre);
        noteFrames.push_back (f);
        return;
    }
    std::vector<double> recent;
    for (size_t i = noteFrames.size() > 9 ? noteFrames.size() - 9 : 0; i < noteFrames.size(); ++i)
        recent.push_back (noteFrames[i].midi);
    const double ref = median (recent);
    if (std::abs (f.midi - ref) > 0.6)
    {
        if (! breakCand.empty() && std::abs (f.midi - breakCand.back().midi) > 0.6) breakCand.clear();
        breakCand.push_back (f);
        if (breakCand.size() >= 3)
        {
            const auto cand = breakCand;
            breakCand.clear();
            // A pitch change with no energy onset nearby (legato / overlapping notes): emit a lower-confidence
            // onset at the change. The first frame that reads the new pitch is centred kPitchOnsetLag after it.
            // It is only emitted once that note is confirmed (long enough, not percussive) in finishNote.
            const size_t prevLen = noteFrames.size();
            double lo = cand.front().midi, hi = lo;
            for (auto& c : cand) { lo = std::min (lo, c.midi); hi = std::max (hi, c.midi); }
            const int64_t pc = cand.front().centre - (int64_t) std::llround (kPitchOnsetLagW * W);
            finishNote();
            if (prevLen >= 8 && hi - lo <= 0.35
                && (lastEnergyOnset < 0 || std::abs (pc - lastEnergyOnset) > (int64_t) (0.06 * fs)))
            {
                lastOnset = pc;
                notePitchOnset = pc;
            }
            else
                lastOnset = -1;
            startNote (cand.front().centre);
            noteFrames = cand;
        }
        return;
    }
    for (auto& c : breakCand) noteFrames.push_back (c);  // short glitch: keep, the outlier filter drops them
    breakCand.clear();
    noteFrames.push_back (f);
}

void Analyzer::finishNote()
{
    if (noteFrames.empty()) return;
    const int64_t end = noteFrames.back().centre + H / 2;
    const double dur = (double) (end - noteStart) / fs;
    std::vector<const Frame*> stable;
    for (auto& fr : noteFrames)
        if (fr.centre >= noteStart + (int64_t) (0.03 * fs) && fr.centre <= end - (int64_t) (0.01 * fs))
            stable.push_back (&fr);
    if (dur >= 0.07 && stable.size() >= 4)
    {
        std::vector<double> m;
        for (auto* fr : stable) m.push_back (fr->midi);
        double med = median (m);
        std::vector<double> keep, dp;
        for (auto* fr : stable)
            if (std::abs (fr->midi - med) <= 0.6) { keep.push_back (fr->midi); dp.push_back (fr->dprime); }
        if (keep.size() >= 4)
        {
            med = median (keep);
            std::vector<double> ad;
            for (double v : keep) ad.push_back (std::abs (v - med));
            NoteEvent e;
            e.midi = med;
            e.nearest = (int) std::lround (med);
            e.cents = (med - e.nearest) * 100.0;
            e.spreadCents = median (ad) * 100.0;
            e.aperiodicity = median (dp);
            const double outlierFrac = 1.0 - (double) keep.size() / (double) stable.size();
            e.poly = e.aperiodicity > kPolyNoteDp || polyEstimate > 0.5;
            e.confidence = clamp01 (1 - 3 * e.aperiodicity) * std::sqrt (std::min (1.0, keep.size() / 12.0))
                         * std::clamp (1 - e.spreadCents / 80.0, 0.2, 1.0) * (1 - outlierFrac);
            // level slope (least squares, dB/s) over the stable frames
            // (frames in the last 30 ms are left out: a normal release would read as a fast decay)
            double st = 0, sl = 0, stt = 0, stl = 0, nS = 0;
            for (auto* fr : stable)
            {
                if (fr->centre > end - (int64_t) (0.03 * fs)) continue;
                const double tt = (double) fr->centre / fs;
                st += tt; sl += fr->levelDb; stt += tt * tt; stl += tt * fr->levelDb; nS += 1;
            }
            if (nS < 6)  // short note: use every stable frame
            {
                st = sl = stt = stl = nS = 0;
                for (auto* fr : stable)
                {
                    const double tt = (double) fr->centre / fs;
                    st += tt; sl += fr->levelDb; stt += tt * tt; stl += tt * fr->levelDb; nS += 1;
                }
            }
            const double den = nS * stt - st * st;
            e.decayDbPerS = (nS >= 3 && den > 0) ? (nS * stl - st * sl) / den : 0.0;
            e.percussive = e.decayDbPerS < kPercSlopeDb;
            if (e.percussive) e.confidence *= kPercFactor;
            if (e.poly) e.confidence = std::min (e.confidence, 0.3);
            double dummy;
            bool g2;
            mapTime ((double) noteStart, e.t0, e.ppq0, e.bpm, e.hasGrid);
            mapTime ((double) end, e.t1, dummy, dummy, g2);
            e.segment = segment;
            notesOut.push_back (e);
            if (notePitchOnset >= 0 && ! e.percussive)
                emitOnset (notePitchOnset, 0.0, true);
        }
    }
    noteFrames.clear();
    gapFrames = 0;
    notePitchOnset = -1;
}

bool Analyzer::mapTime (double s, double& t, double& ppq, double& bpm, bool& hasGrid) const
{
    if (timeline.empty()) { t = ppq = 0; bpm = 120; hasGrid = false; return false; }
    size_t i = timeline.size() - 1;
    while (i > 0 && (double) timeline[i].start > s) --i;
    const auto& r = timeline[i];
    const double dt = (s - (double) r.start) / fs;
    t = r.pos.timeSec + dt;
    bpm = r.pos.bpm;
    hasGrid = r.pos.hasPpq && r.pos.bpm > 0;
    ppq = hasGrid ? r.pos.ppq + dt * r.pos.bpm / 60.0 : 0;
    return true;
}

std::vector<NoteEvent> Analyzer::takeNotes() { auto v = std::move (notesOut); notesOut.clear(); return v; }
std::vector<OnsetEvent> Analyzer::takeOnsets() { auto v = std::move (onsetsOut); onsetsOut.clear(); return v; }
std::vector<Coverage> Analyzer::takeCoverage()
{
    auto v = std::move (coverOut);
    coverOut.clear();
    if (active) v.push_back ({ segment, segT0, std::max (segT0, segT1 - 0.5) });  // in progress
    return v;
}

// ---------------- flags
bool gridDeviationMs (double ppq, double bpm, double gridPerQuarter, double& devMs, double& gridPpq)
{
    if (bpm <= 0 || gridPerQuarter <= 0) return false;
    gridPpq = std::round (ppq * gridPerQuarter) / gridPerQuarter;
    devMs = (ppq - gridPpq) * 60000.0 / bpm;
    return true;
}

std::vector<Flag> buildFlags (const std::vector<NoteEvent>& notes, const std::vector<OnsetEvent>& onsets, const FilterSettings& fs)
{
    std::vector<Flag> out;
    const double shift = 12.0 * std::log2 (fs.a4 / 440.0);
    for (size_t ni = 0; ni < notes.size(); ++ni)
    {
        const auto& n = notes[ni];
        const double m = n.midi - shift;
        const int nearest = (int) std::lround (m);
        const double cents = (m - nearest) * 100.0;
        if (std::abs (cents) <= fs.pitchCents) continue;
        Flag f;
        f.type = FlagType::pitch;
        f.t0 = n.t0; f.t1 = n.t1;
        f.value = cents;
        f.confidence = n.confidence;
        f.poly = n.poly;
        f.lowConfidence = n.confidence < fs.minConfidence;
        f.note = nearest;
        f.bpm = n.bpm;
        f.gridPpq = n.hasGrid ? n.ppq0 : -1;
        f.index = (int) ni;
        if (f.lowConfidence && ! fs.showLowConfidence) continue;
        out.push_back (f);
    }
    for (size_t oi = 0; oi < onsets.size(); ++oi)
    {
        const auto& o = onsets[oi];
        if (! o.hasGrid) continue;
        double dev, g;
        if (! gridDeviationMs (o.ppq, o.bpm, fs.gridPerQuarter, dev, g) || std::abs (dev) <= fs.timingMs) continue;
        Flag f;
        f.type = FlagType::timing;
        const double gridT = o.t - dev / 1000.0;
        f.t0 = std::min (o.t, gridT); f.t1 = std::max (o.t, gridT);
        f.value = dev;
        f.confidence = o.confidence;
        f.poly = o.poly;
        f.lowConfidence = o.confidence < fs.minConfidence;
        f.gridPpq = g;
        f.bpm = o.bpm;
        f.index = (int) oi;
        if (f.lowConfidence && ! fs.showLowConfidence) continue;
        out.push_back (f);
    }
    std::stable_sort (out.begin(), out.end(), [] (const Flag& a, const Flag& b) { return a.t0 < b.t0; });
    return out;
}

std::string noteName (int midi)
{
    static const char* n[] = { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" };
    const int pc = ((midi % 12) + 12) % 12;
    const int oct = (midi - pc) / 12 - 1;
    return std::string (n[pc]) + std::to_string (oct);
}
} // namespace tk::flag
