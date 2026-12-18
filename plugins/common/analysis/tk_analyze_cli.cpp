// tk_analyze: stream a WAV file through the C++ analysis core and print tk.track_stats JSON.
// Usage: tk_analyze <file.wav> [--block N] [--out stats.json]
// Reads in blocks (never loads the whole file). Supports PCM 16/24/32 and float32, incl. EXTENSIBLE.
#include "tk_analysis.h"

#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

namespace
{
struct WavReader
{
    std::FILE* f = nullptr;
    int channels = 0, bits = 0, format = 0; // 1 = PCM, 3 = float
    double rate = 0;
    uint64_t dataLeft = 0;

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
                if (fmt == 0xFFFE && sz >= 26) std::memcpy (&fmt, &b[24], 2); // SubFormat GUID's first 2 bytes
                format = fmt; channels = ch; rate = sr; bits = bps;
                if (sz & 1) std::fgetc (f);
            }
            else if (! std::memcmp (id, "data", 4)) { dataLeft = sz; return channels > 0; }
            else std::fseek (f, (long) (sz + (sz & 1)), SEEK_CUR);
        }
        err = "no data chunk";
        return false;
    }

    // Reads up to n frames into planar float buffers; returns frames read.
    int read (std::vector<std::vector<float>>& out, int n)
    {
        const int bpsBytes = bits / 8, frameBytes = bpsBytes * channels;
        const uint64_t want = std::min<uint64_t> ((uint64_t) n * frameBytes, dataLeft - dataLeft % frameBytes);
        std::vector<unsigned char> raw ((size_t) want);
        const size_t got = std::fread (raw.data(), 1, raw.size(), f);
        dataLeft -= got;
        const int frames = (int) (got / frameBytes);
        for (int i = 0; i < frames; ++i)
            for (int ch = 0; ch < channels; ++ch)
            {
                const unsigned char* p = &raw[(size_t) (i * frameBytes + ch * bpsBytes)];
                float v = 0;
                if (format == 3 && bits == 32) std::memcpy (&v, p, 4);
                else if (bits == 16) { int16_t s; std::memcpy (&s, p, 2); v = s / 32768.0f; }
                else if (bits == 24) { int32_t s = (p[0] << 8) | (p[1] << 16) | (p[2] << 24); v = (float) ((s >> 8) / 8388608.0); }
                else if (bits == 32) { int32_t s; std::memcpy (&s, p, 4); v = (float) (s / 2147483648.0); }
                out[(size_t) ch][(size_t) i] = v;
            }
        return frames;
    }
};

std::string jsonEscape (const std::string& s)
{
    std::string o;
    for (char c : s) { if (c == '\\' || c == '"') o += '\\'; o += c; }
    return o;
}
} // namespace

#ifdef _WIN32
 #define NOMINMAX
 #include <windows.h>
 #include <psapi.h>
 #pragma comment(lib, "psapi.lib")
static double peakWorkingSetMB()
{
    PROCESS_MEMORY_COUNTERS pmc {};
    GetProcessMemoryInfo (GetCurrentProcess(), &pmc, sizeof pmc);
    return (double) pmc.PeakWorkingSetSize / (1024.0 * 1024.0);
}
#else
static double peakWorkingSetMB() { return -1; }
#endif

// --synthetic SECONDS: stream generated stereo noise (no file) and report peak memory.
static int runSynthetic (double seconds)
{
    const double fs = 48000;
    tk::analysis::StreamingAnalyzer an (fs, 2);
    const int block = 4096;
    std::vector<float> l ((size_t) block), r ((size_t) block);
    const float* ptrs[2] = { l.data(), r.data() };
    uint32_t seed = 12345;
    auto rnd = [&seed] { seed = seed * 1664525u + 1013904223u; return (float) ((double) seed / 4294967296.0 * 0.2 - 0.1); };
    const auto total = (int64_t) (seconds * fs);
    double mbAtTenth = 0;
    for (int64_t done = 0; done < total; done += block)
    {
        for (int i = 0; i < block; ++i) { l[(size_t) i] = rnd(); r[(size_t) i] = rnd(); }
        an.process (ptrs, block);
        if (mbAtTenth == 0 && done >= total / 10) mbAtTenth = peakWorkingSetMB();
    }
    const auto s = an.computeStats();
    std::printf ("{\"seconds\":%.0f,\"peak_ws_mb_at_10pct\":%.2f,\"peak_ws_mb_end\":%.2f,\"integrated_lufs\":%.4f,\"frames\":%lld}\n",
                 seconds, mbAtTenth, peakWorkingSetMB(), s.integratedLufs.value_or (-999), (long long) s.frames);
    return 0;
}

int main (int argc, char** argv)
{
    if (argc < 2) { std::cerr << "usage: tk_analyze <file.wav> [--block N] [--out file] | --synthetic SECONDS\n"; return 2; }
    if (! std::strcmp (argv[1], "--synthetic") && argc > 2) return runSynthetic (std::atof (argv[2]));
    int block = 65536;
    std::string out;
    for (int i = 2; i < argc; ++i)
    {
        if (! std::strcmp (argv[i], "--block") && i + 1 < argc) block = std::max (1, std::atoi (argv[++i]));
        else if (! std::strcmp (argv[i], "--out") && i + 1 < argc) out = argv[++i];
    }
    WavReader r;
    std::string err;
    if (! r.open (argv[1], err)) { std::cerr << "error: " << err << "\n"; return 1; }
    if (r.channels > 2) { std::cerr << "error: only mono/stereo\n"; return 1; }
    tk::analysis::StreamingAnalyzer an (r.rate, r.channels);
    std::vector<std::vector<float>> bufs ((size_t) r.channels, std::vector<float> ((size_t) block));
    std::vector<const float*> ptrs ((size_t) r.channels);
    for (;;)
    {
        const int n = r.read (bufs, block);
        if (n <= 0) break;
        for (int ch = 0; ch < r.channels; ++ch) ptrs[(size_t) ch] = bufs[(size_t) ch].data();
        an.process (ptrs.data(), n);
    }
    std::fclose (r.f);
    const auto json = an.computeStats().toJson ("{\"kind\":\"file\",\"path\":\"" + jsonEscape (argv[1]) + "\"}");
    if (out.empty()) std::cout << json << "\n";
    else std::ofstream (out) << json << "\n";
    return 0;
}
