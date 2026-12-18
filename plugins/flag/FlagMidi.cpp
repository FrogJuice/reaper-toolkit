#include "FlagMidi.h"

#include <algorithm>
#include <cmath>

namespace tk::flag::midi
{
namespace
{
// Krumhansl-Kessler key profiles.
constexpr std::array<double, 12> kMajor { 6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88 };
constexpr std::array<double, 12> kMinor { 6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17 };
const char* kNames[] = { "C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B" };

double corr (const std::array<double, 12>& a, const std::array<double, 12>& b, int rot)
{
    double ma = 0, mb = 0;
    for (int i = 0; i < 12; ++i) { ma += a[(size_t) i]; mb += b[(size_t) i]; }
    ma /= 12; mb /= 12;
    double num = 0, da = 0, db = 0;
    for (int i = 0; i < 12; ++i)
    {
        const double x = a[(size_t) ((i + rot) % 12)] - ma, y = b[(size_t) i] - mb;
        num += x * y; da += x * x; db += y * y;
    }
    return (da > 0 && db > 0) ? num / std::sqrt (da * db) : 0;
}
} // namespace

std::string keyName (const Key& k)
{
    return k.valid ? std::string (kNames[k.tonic]) + (k.minor ? " minor" : " major") : std::string ("unknown");
}

Key keyFromIndex (int idx)
{
    Key k;
    k.tonic = ((idx % 12) + 12) % 12;
    k.minor = idx >= 12;
    k.confidence = 1;
    k.valid = idx >= 0 && idx < 24;
    return k;
}

Key detectKey (const std::vector<Note>& notes)
{
    std::array<double, 12> h {};
    double total = 0;
    for (auto& n : notes)
    {
        const double w = std::max (0.0, n.qnEnd - n.qnStart);
        h[(size_t) (((n.pitch % 12) + 12) % 12)] += w;
        total += w;
    }
    Key best;
    if (total <= 0 || notes.size() < 8) return best;  // too little material
    double r1 = -2, r2 = -2;
    for (int idx = 0; idx < 24; ++idx)
    {
        const double r = corr (h, idx < 12 ? kMajor : kMinor, idx % 12);
        if (r > r1) { r2 = r1; r1 = r; best = keyFromIndex (idx); }
        else if (r > r2) r2 = r;
    }
    // Confidence: how clearly the best key beats the runner-up (relative major/minor often run close).
    best.confidence = std::clamp ((r1 - r2) / 0.15 + 0.4, 0.0, 1.0) * std::clamp (r1 / 0.6, 0.0, 1.0);
    return best;
}

bool inKey (int pitch, const Key& k)
{
    static const bool major[12] = { 1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1 };
    static const bool minor[12] = { 1, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1, 1 };  // natural + raised 7th
    const int d = (((pitch - k.tonic) % 12) + 12) % 12;
    return k.minor ? minor[d] : major[d];
}

int nearestInKey (int pitch, const Key& k)
{
    for (int d = 1; d <= 2; ++d)
    {
        if (inKey (pitch - d, k)) return pitch - d;
        if (inKey (pitch + d, k)) return pitch + d;
    }
    return pitch;
}

std::vector<MidiFlag> analyse (const std::vector<Note>& notes, const Key& key, const Settings& s)
{
    std::vector<MidiFlag> out;
    for (auto& n : notes)
    {
        if (s.gridPerQuarter > 0 && n.bpm > 0)
        {
            const double g = std::round (n.qnStart * s.gridPerQuarter) / s.gridPerQuarter;
            const double devMs = (n.qnStart - g) * 60000.0 / n.bpm;
            if (std::abs (devMs) > s.timingMs)
            {
                MidiFlag f;
                f.type = MidiFlag::offGrid;
                f.note = &n;
                f.value = devMs;
                f.gridQn = g;
                f.fixTicks = -(n.qnStart - g) * n.ticksPerQn;
                f.confidence = 1.0;  // exact: read from the MIDI data, not measured
                out.push_back (f);
            }
        }
        if (s.checkKey && key.valid && ! inKey (n.pitch, key))
        {
            MidiFlag f;
            f.type = MidiFlag::outOfKey;
            f.note = &n;
            const int target = nearestInKey (n.pitch, key);
            f.value = n.pitch - target;
            f.fixSemitones = target - n.pitch;
            f.confidence = key.confidence;  // only as sure as the key
            out.push_back (f);
        }
    }
    std::stable_sort (out.begin(), out.end(), [] (const MidiFlag& a, const MidiFlag& b) { return a.note->tStart < b.note->tStart; });
    return out;
}
} // namespace tk::flag::midi
