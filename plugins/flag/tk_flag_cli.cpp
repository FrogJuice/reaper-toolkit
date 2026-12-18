// tk_flag_cli: run the FLAG v1 analysis core over a WAV file offline, exactly as the plugin would
// during a playback pass (same core, same flag rules), and print JSON.
// Usage: tk_flag_cli <file.wav> [--bpm 120] [--start 0] [--grid 4] [--pitch 20] [--timing 15]
//                    [--minconf 0.5] [--a4 440] [--block 512] [--out result.json]
// --start = project time (s) of the file's first sample; PPQ is derived from a constant tempo.
#include "FlagCore.h"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace
{
struct WavReader
{
    std::FILE* f = nullptr;
    int channels = 0, bits = 0, format = 0;
    double rate = 0;
    uint64_t dataLeft = 0;
    ~WavReader() { if (f) std::fclose (f); }

    bool open (const char* path, std::string& err)
    {
        f = std::fopen (path, "rb");
        if (! f) { err = "cannot open"; return false; }
        char id[4]; uint32_t sz;
        if (std::fread (id, 1, 4, f) != 4 || std::memcmp (id, "RIFF", 4)) { err = "not RIFF"; return false; }
        std::fread (&sz, 4, 1, f);
        if (std::fread (id, 1, 4, f) != 4 || std::memcmp (id, "WAVE", 4)) { err = "not WAVE"; return false; }
        while (std::fread (id, 1, 4, f) == 4 && std::fread (&sz, 4, 1, f) == 1)
        {
            if (! std::memcmp (id, "fmt ", 4))
            {
                std::vector<unsigned char> b (sz);
                std::fread (b.data(), 1, sz, f);
                uint16_t fmt, ch, bps; uint32_t sr;
                std::memcpy (&fmt, &b[0], 2); std::memcpy (&ch, &b[2], 2); std::memcpy (&sr, &b[4], 4); std::memcpy (&bps, &b[14], 2);
                if (fmt == 0xFFFE && sz >= 26) std::memcpy (&fmt, &b[24], 2);
                format = fmt; channels = ch; rate = sr; bits = bps;
                if (sz & 1) std::fgetc (f);
            }
            else if (! std::memcmp (id, "data", 4)) { dataLeft = sz; return channels > 0; }
            else std::fseek (f, (long) (sz + (sz & 1)), SEEK_CUR);
        }
        err = "no data chunk";
        return false;
    }

    // Reads up to n frames, downmixed to mono; returns frames read.
    int readMono (std::vector<float>& out, int n)
    {
        const int bpsBytes = bits / 8, frameBytes = bpsBytes * channels;
        const uint64_t want = std::min<uint64_t> ((uint64_t) n * frameBytes, dataLeft - dataLeft % frameBytes);
        std::vector<unsigned char> raw ((size_t) want);
        const size_t got = std::fread (raw.data(), 1, raw.size(), f);
        dataLeft -= got;
        const int frames = (int) (got / frameBytes);
        out.assign ((size_t) frames, 0.0f);
        for (int i = 0; i < frames; ++i)
        {
            double acc = 0;
            for (int ch = 0; ch < channels; ++ch)
            {
                const unsigned char* p = &raw[(size_t) (i * frameBytes + ch * bpsBytes)];
                float v = 0;
                if (format == 3 && bits == 32) std::memcpy (&v, p, 4);
                else if (bits == 16) { int16_t s; std::memcpy (&s, p, 2); v = s / 32768.0f; }
                else if (bits == 24) { int32_t s = (p[0] << 8) | (p[1] << 16) | (p[2] << 24); v = (float) ((s >> 8) / 8388608.0); }
                else if (bits == 32) { int32_t s; std::memcpy (&s, p, 4); v = (float) (s / 2147483648.0); }
                acc += v;
            }
            out[(size_t) i] = (float) (acc / channels);
        }
        return frames;
    }
};

std::string num (double v)
{
    if (! std::isfinite (v)) return "null";
    std::ostringstream o;
    o.precision (10);
    o << v;
    return o.str();
}
} // namespace

int main (int argc, char** argv)
{
    if (argc < 2) { std::cerr << "usage: tk_flag_cli <file.wav> [--bpm B] [--start S] [--grid G] [--pitch C] [--timing MS] [--minconf X] [--a4 HZ] [--block N] [--out F]\n"; return 2; }
    double bpm = 120, start = 0;
    int block = 512;
    std::string outPath;
    tk::flag::FilterSettings fs;
    for (int i = 2; i + 1 < argc; i += 2)
    {
        const std::string k = argv[i];
        const double v = std::atof (argv[i + 1]);
        if (k == "--bpm") bpm = v;
        else if (k == "--start") start = v;
        else if (k == "--grid") fs.gridPerQuarter = v;
        else if (k == "--pitch") fs.pitchCents = v;
        else if (k == "--timing") fs.timingMs = v;
        else if (k == "--minconf") fs.minConfidence = v;
        else if (k == "--a4") fs.a4 = v;
        else if (k == "--block") block = (int) v;
        else if (k == "--out") outPath = argv[i + 1];
    }
    WavReader r;
    std::string err;
    if (! r.open (argv[1], err)) { std::cerr << "error: " << err << "\n"; return 1; }

    tk::flag::Analyzer an (r.rate);  // analysis at A4 = 440; --a4 retunes when flags are built
    std::vector<tk::flag::NoteEvent> notes;
    std::vector<tk::flag::OnsetEvent> onsets;
    std::vector<float> buf;
    int64_t pos = 0;
    for (;;)
    {
        const int got = r.readMono (buf, block);
        if (got <= 0) break;
        tk::flag::HostPos hp;
        hp.playing = true;
        hp.hasPpq = true;
        hp.timeSec = start + (double) pos / r.rate;
        hp.bpm = bpm;
        hp.ppq = hp.timeSec * bpm / 60.0;
        an.process (buf.data(), got, hp);
        pos += got;
        for (auto& e : an.takeNotes()) notes.push_back (e);
        for (auto& e : an.takeOnsets()) onsets.push_back (e);
    }
    an.flush();
    for (auto& e : an.takeNotes()) notes.push_back (e);
    for (auto& e : an.takeOnsets()) onsets.push_back (e);

    const auto flags = tk::flag::buildFlags (notes, onsets, fs);
    std::ostringstream o;
    o << "{\"format\":\"tk.flag_cli\",\"core_version\":" << tk::flag::kCoreVersion << ",\"sample_rate\":" << num (r.rate)
      << ",\"bpm\":" << num (bpm) << ",\"grid\":" << num (fs.gridPerQuarter) << ",\"notes\":[";
    for (size_t i = 0; i < notes.size(); ++i)
    {
        auto& n = notes[i];
        o << (i ? "," : "") << "{\"t0\":" << num (n.t0) << ",\"t1\":" << num (n.t1) << ",\"midi\":" << num (n.midi)
          << ",\"nearest\":" << n.nearest << ",\"cents\":" << num (n.cents) << ",\"spread\":" << num (n.spreadCents)
          << ",\"aperiodicity\":" << num (n.aperiodicity) << ",\"poly\":" << (n.poly ? "true" : "false") << ",\"percussive\":" << (n.percussive ? "true" : "false")
          << ",\"decay_db_s\":" << num (n.decayDbPerS) << ",\"confidence\":" << num (n.confidence) << "}";
    }
    o << "],\"onsets\":[";
    for (size_t i = 0; i < onsets.size(); ++i)
    {
        auto& e = onsets[i];
        double dev = 0, g = 0;
        tk::flag::gridDeviationMs (e.ppq, e.bpm, fs.gridPerQuarter, dev, g);
        o << (i ? "," : "") << "{\"t\":" << num (e.t) << ",\"ppq\":" << num (e.ppq) << ",\"dev_ms\":" << num (dev)
          << ",\"strength_db\":" << num (e.strengthDb) << ",\"from_pitch\":" << (e.fromPitch ? "true" : "false") << ",\"poly\":" << (e.poly ? "true" : "false")
          << ",\"confidence\":" << num (e.confidence) << "}";
    }
    o << "],\"flags\":[";
    for (size_t i = 0; i < flags.size(); ++i)
    {
        auto& f = flags[i];
        o << (i ? "," : "") << "{\"type\":\"" << (f.type == tk::flag::FlagType::pitch ? "pitch" : "timing")
          << "\",\"t0\":" << num (f.t0) << ",\"t1\":" << num (f.t1) << ",\"value\":" << num (f.value)
          << ",\"confidence\":" << num (f.confidence) << ",\"poly\":" << (f.poly ? "true" : "false") << "}";
    }
    o << "]}\n";
    if (outPath.empty()) std::cout << o.str();
    else { std::ofstream fo (outPath, std::ios::binary); fo << o.str(); }
    return 0;
}
