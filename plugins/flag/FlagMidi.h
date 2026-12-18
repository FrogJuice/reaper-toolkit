#pragma once
// FLAG v1 (MIDI): off-grid and out-of-key checks on MIDI notes. Pure C++ (no JUCE, no REAPER).
// The plugin feeds it the notes of its track's MIDI items, read through REAPER's API on the GUI thread
// (exact positions: no measurement involved). glue/tk_glue/midi_analysis.py implements the same rules.
// Spec: shared/spec/flag-v1.md (MIDI section).

#include <array>
#include <string>
#include <vector>

namespace tk::flag::midi
{
struct Note
{
    double qnStart = 0, qnEnd = 0;   // project position in quarter notes
    double tStart = 0, tEnd = 0;     // project time (s)
    double bpm = 120;                // tempo at the note start
    double ppqStart = 0;             // take ticks (for the suggested fix)
    double ticksPerQn = 960;
    int pitch = 60, velocity = 100, channel = 0;
    int index = -1;                  // note index in the take (MIDI_GetNote order)
    std::string itemGuid, takeGuid;
};

struct Key
{
    int tonic = 0;        // 0 = C
    bool minor = false;
    double confidence = 0;  // 0..1 (correlation margin over the runner-up key; 1 for a user-set key)
    bool valid = false;
};

std::string keyName (const Key&);      // "E minor"
Key keyFromIndex (int idx);            // 0..11 = C..B major, 12..23 = C..B minor
Key detectKey (const std::vector<Note>&);  // Krumhansl-Kessler profiles, duration-weighted pitch classes
bool inKey (int pitch, const Key&);    // major scale; minor = natural minor + raised 7th (harmonic minor)
int nearestInKey (int pitch, const Key&);  // closest in-key pitch (ties go down)

struct Settings
{
    double timingMs = 15;
    double gridPerQuarter = 4;
    bool checkKey = true;
};

struct MidiFlag
{
    enum Type { offGrid, outOfKey } type = offGrid;
    const Note* note = nullptr;
    double value = 0;        // ms (+ = late) or semitones (+ = above the nearest in-key note)
    double gridQn = 0;       // nearest grid line (off-grid)
    double fixTicks = 0;     // move by this many take ticks (off-grid)
    int fixSemitones = 0;    // transpose by this (out-of-key)
    double confidence = 1;
};

std::vector<MidiFlag> analyse (const std::vector<Note>&, const Key&, const Settings&);
} // namespace tk::flag::midi
