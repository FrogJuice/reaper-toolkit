// Offline MASTER render/test tool: same MasterEngine as the plugin, driven over a WAV file.
//
//   tk_master_render --profile P.profile.json --in in.wav --out out.wav [--ceiling -1] [--eq 1] [--width 1]
//                    [--report report.json] [--max-refine 3]
//                    [--dyn 1] [--glue 0] [--sat 0] [--excite 0] [--excite-freq 5000]   (amounts 0..1)
//
// Steps: learn input stats -> compute match -> render + measure output loudness, refine the trim until within
// 0.1 LU (max N passes) -> final render (latency compensated) -> measure output and the loudness-matched
// A/B bypass. Writes a JSON report with before/after numbers.

#include "MasterCore.h"

#include <juce_audio_formats/juce_audio_formats.h>
#include <juce_events/juce_events.h>
#include <iostream>

using namespace tk::master;
using tk::analysis::StreamingAnalyzer;
using tk::analysis::TrackStats;

namespace
{
juce::String arg (const juce::StringArray& a, const juce::String& k, const juce::String& def = {})
{
    const int i = a.indexOf (k);
    return (i >= 0 && i + 1 < a.size()) ? a[i + 1] : def;
}

struct Audio { juce::AudioBuffer<float> buf; double fs = 0; };

Audio readWav (const juce::File& f)
{
    juce::AudioFormatManager fm; fm.registerBasicFormats();
    std::unique_ptr<juce::AudioFormatReader> r (fm.createReaderFor (f));
    if (! r) throw std::runtime_error ("cannot read " + f.getFullPathName().toStdString());
    Audio a; a.fs = r->sampleRate;
    a.buf.setSize (2, (int) r->lengthInSamples);
    r->read (&a.buf, 0, (int) r->lengthInSamples, 0, true, true);
    if (r->numChannels == 1) a.buf.copyFrom (1, 0, a.buf, 0, 0, a.buf.getNumSamples());
    return a;
}

TrackStats analyze (const juce::AudioBuffer<float>& b, double fs)
{
    StreamingAnalyzer an (fs, 2);
    const float* ch[2];
    for (int pos = 0; pos < b.getNumSamples(); pos += 4096)
    {
        const int n = std::min (4096, b.getNumSamples() - pos);
        ch[0] = b.getReadPointer (0, pos); ch[1] = b.getReadPointer (1, pos);
        an.process (ch, n);
    }
    return an.computeStats();
}

// Runs the engine over the input and returns the latency-compensated output (same length as input).
struct Colour { double glue = 0, sat = 0, excite = 0, exciteHz = 5000; };
Colour gColour;

juce::AudioBuffer<float> render (const Audio& in, const MatchResult& m, double ceiling, double trim, bool ab, double compDb)
{
    MasterEngine e;
    e.setCeilingDb (ceiling); e.setTrimDb (trim); e.setBypass (ab); e.setOutputCompDb (compDb);
    e.setGlue (gColour.glue, -predictGlueDeltaDb (m, gColour.glue));
    e.setSaturation (gColour.sat);
    e.setExciter (gColour.excite, gColour.exciteHz);
    const int block = 512;
    e.prepareWith (in.fs, block, &m);
    const int lat = e.latency(), N = in.buf.getNumSamples();
    juce::AudioBuffer<float> out (2, N), tmp (2, block);
    for (int pos = 0; pos < N + lat; pos += block)
    {
        const int n = block;
        tmp.clear();
        for (int c = 0; c < 2; ++c)
            for (int i = 0; i < n; ++i)
                if (pos + i < N) tmp.setSample (c, i, in.buf.getSample (c, pos + i));
        e.process (tmp);
        for (int c = 0; c < 2; ++c)
            for (int i = 0; i < n; ++i)
            {
                const int o = pos + i - lat;
                if (o >= 0 && o < N) out.setSample (c, o, tmp.getSample (c, i));
            }
    }
    return out;
}

juce::var opt (const std::optional<double>& v) { return v ? juce::var (*v) : juce::var(); }
} // namespace

int main (int argc, char** argv)
{
    juce::StringArray a;
    for (int i = 1; i < argc; ++i) a.add (argv[i]);
    if (! a.contains ("--profile") || ! a.contains ("--in"))
    {
        std::cerr << "usage: tk_master_render --profile P --in in.wav [--out out.wav] [--ceiling -1] [--eq 1] [--width 1] [--report r.json]\n";
        return 2;
    }
    try
    {
        juce::String err;
        auto prof = loadProfile (juce::File (arg (a, "--profile")), &err);
        if (! prof.valid) { std::cerr << err << "\n"; return 2; }
        auto in = readWav (juce::File (arg (a, "--in")));
        const double ceiling = arg (a, "--ceiling", "-1").getDoubleValue();
        MatchSettings ms;
        ms.eqAmount = arg (a, "--eq", "1").getDoubleValue();
        ms.widthAmount = arg (a, "--width", "1").getDoubleValue();
        ms.dynAmount = arg (a, "--dyn", "1").getDoubleValue();
        gColour.glue = arg (a, "--glue", "0").getDoubleValue();
        gColour.sat = arg (a, "--sat", "0").getDoubleValue();
        gColour.excite = arg (a, "--excite", "0").getDoubleValue();
        gColour.exciteHz = arg (a, "--excite-freq", "5000").getDoubleValue();
        const int maxRefine = arg (a, "--max-refine", "3").getIntValue();

        auto sIn = analyze (in.buf, in.fs);
        auto m = computeMatch (sIn, prof, ms);
        if (! m.valid) { std::cerr << "match failed (silent or mono input?)\n"; return 3; }
        const bool noGain = a.contains ("--no-gain");   // test mode: EQ/width/limiter only
        if (noGain) m.gainDb = 0;

        double trim = 0;
        juce::Array<juce::var> passes;
        juce::AudioBuffer<float> out;
        TrackStats sOut;
        for (int pass = 0; pass <= maxRefine; ++pass)
        {
            out = render (in, m, ceiling, trim, false, 0);
            sOut = analyze (out, in.fs);
            const double err2 = prof.targetLufs - *sOut.integratedLufs;
            passes.add (juce::var (*sOut.integratedLufs));
            if (std::abs (err2) <= 0.1 || pass == maxRefine || noGain) break;
            trim += err2;
        }
        // A/B: the bypass is the delay-compensated dry signal at its own level; "level-match" turns the
        // processed signal down by the measured loudness difference so both sides compare at equal loudness.
        auto ab = render (in, m, ceiling, trim, true, 0);
        auto sAb = analyze (ab, in.fs);
        const double compDb = std::min (0.0, *sIn.integratedLufs - *sOut.integratedLufs);
        auto lm = render (in, m, ceiling, trim, false, compDb);
        auto sLm = analyze (lm, in.fs);

        if (a.contains ("--out"))
        {
            juce::File of (arg (a, "--out"));
            of.deleteFile();
            juce::WavAudioFormat wav;
            std::unique_ptr<juce::OutputStream> os (of.createOutputStream().release());
            auto opts = juce::AudioFormatWriterOptions().withSampleRate (in.fs).withNumChannels (2).withBitsPerSample (32)
                            .withSampleFormat (juce::AudioFormatWriterOptions::SampleFormat::floatingPoint);
            auto w = wav.createWriterFor (os, opts);
            if (! w) throw std::runtime_error ("cannot write output");
            w->writeFromAudioSampleBuffer (out, 0, out.getNumSamples());
        }

        auto* rep = new juce::DynamicObject();
        auto bands = [] (const BandArray& x) { juce::Array<juce::var> v; for (double d : x) v.add (d); return juce::var (v); };
        rep->setProperty ("profile", prof.name);
        rep->setProperty ("sample_rate", in.fs);
        { MasterEngine le; le.prepare (in.fs, 512); rep->setProperty ("latency_samples", le.latency()); }
        rep->setProperty ("target_lufs", prof.targetLufs);
        rep->setProperty ("ceiling_dbtp", ceiling);
        rep->setProperty ("input_lufs", opt (sIn.integratedLufs));
        rep->setProperty ("input_true_peak_dbtp", opt (sIn.truePeakDbtp));
        rep->setProperty ("output_lufs", opt (sOut.integratedLufs));
        rep->setProperty ("output_true_peak_dbtp", opt (sOut.truePeakDbtp));
        rep->setProperty ("output_lra_lu", opt (sOut.lraLu));
        rep->setProperty ("ab_bypass_lufs", opt (sAb.integratedLufs));
        rep->setProperty ("ab_bypass_true_peak_dbtp", opt (sAb.truePeakDbtp));
        rep->setProperty ("ab_level_matched_lufs", opt (sLm.integratedLufs));
        rep->setProperty ("ab_level_matched_true_peak_dbtp", opt (sLm.truePeakDbtp));
        rep->setProperty ("target_reached", std::abs (prof.targetLufs - *sOut.integratedLufs) <= 0.5);
        rep->setProperty ("spectral_error_before_db", spectralErrorDb (sIn, prof));
        rep->setProperty ("spectral_error_after_db", spectralErrorDb (sOut, prof));
        rep->setProperty ("width_error_before", widthErrorRms (sIn, prof));
        rep->setProperty ("width_error_after", widthErrorRms (sOut, prof));
        rep->setProperty ("match_gain_db", m.gainDb);
        rep->setProperty ("eq_loudness_delta_db", m.eqLoudnessDeltaDb);
        rep->setProperty ("refine_trim_db", trim);
        rep->setProperty ("refine_pass_lufs", passes);
        auto spread = [] (const TrackStats& t) { return (t.shortTermPercentiles[6] && t.shortTermPercentiles[1])
                                                    ? juce::var (*t.shortTermPercentiles[6] - *t.shortTermPercentiles[1]) : juce::var(); };
        rep->setProperty ("input_spread_lu", spread (sIn));
        rep->setProperty ("output_spread_lu", spread (sOut));
        rep->setProperty ("profile_spread_lu", m.profileSpreadLu);
        rep->setProperty ("input_lra_lu", opt (sIn.lraLu));
        rep->setProperty ("profile_lra_lu", prof.lraMean);
        rep->setProperty ("input_crest_db", opt (sIn.crestDb));
        rep->setProperty ("output_crest_db", opt (sOut.crestDb));
        rep->setProperty ("dyn_ratio", m.dynRatio);
        rep->setProperty ("dyn_threshold_db", m.dynThresholdDb);
        rep->setProperty ("dyn_loudness_delta_db", m.dynLoudnessDeltaDb);
        rep->setProperty ("glue", gColour.glue);
        rep->setProperty ("glue_makeup_db", -predictGlueDeltaDb (m, gColour.glue));
        rep->setProperty ("saturation", gColour.sat);
        rep->setProperty ("excite", gColour.excite);
        rep->setProperty ("excite_freq_hz", gColour.exciteHz);
        rep->setProperty ("mid_db", bands (m.midDb));
        rep->setProperty ("side_db", bands (m.sideDb));
        auto json = juce::JSON::toString (juce::var (rep));
        if (a.contains ("--report")) juce::File (arg (a, "--report")).replaceWithText (json);
        std::cout << json << std::endl;
        return 0;
    }
    catch (const std::exception& e)
    {
        std::cerr << e.what() << "\n";
        return 1;
    }
}
