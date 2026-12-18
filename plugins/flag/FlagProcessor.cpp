#include "FlagProcessor.h"
#include "FlagEditor.h"

#include <algorithm>
#include <cmath>
#include <map>

using namespace tk::flag;
namespace midi = tk::flag::midi;

namespace
{
constexpr int kMaxLiveEvents = 20000;
const double kGridPerQuarter[] = { 1, 2, 4, 8, 3, 6 };  // 1/4, 1/8, 1/16, 1/32, 1/8T, 1/16T
const juce::String kNoGuid = "{00000000-0000-0000-0000-000000000000}";

juce::String fmtCents (double c) { return (c >= 0 ? "+" : "") + juce::String (c, 1) + " c"; }
juce::String fmtMs (double m) { return (m >= 0 ? "+" : "") + juce::String (m, 1) + " ms"; }
} // namespace

juce::AudioProcessorValueTreeState::ParameterLayout FlagProcessor::layout()
{
    using namespace juce;
    std::vector<std::unique_ptr<RangedAudioParameter>> p;
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "analyze", 1 }, "Analyze during playback", true));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "pitch", 1 }, "Pitch threshold", NormalisableRange<float> (5, 100, 1), 20.0f,
                                                         AudioParameterFloatAttributes().withLabel ("cents")));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "timing", 1 }, "Timing threshold", NormalisableRange<float> (2, 100, 1), 15.0f,
                                                         AudioParameterFloatAttributes().withLabel ("ms")));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "minconf", 1 }, "Min confidence", NormalisableRange<float> (0, 1, 0.05f), 0.5f));
    p.push_back (std::make_unique<AudioParameterChoice> (ParameterID { "grid", 1 }, "Grid",
                                                          StringArray { "1/4", "1/8", "1/16", "1/32", "1/8T", "1/16T" }, 2));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "a4", 1 }, "Tuning A4", NormalisableRange<float> (415, 466, 0.5f), 440.0f,
                                                         AudioParameterFloatAttributes().withLabel ("Hz")));
    {
        StringArray keys { "Auto (detect)", "Off" };
        for (int i = 0; i < 24; ++i) keys.add (juce::String (tk::flag::midi::keyName (tk::flag::midi::keyFromIndex (i))));
        p.push_back (std::make_unique<AudioParameterChoice> (ParameterID { "key", 1 }, "Key (MIDI)", keys, 0));
    }
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "showlow", 1 }, "Show low-confidence flags", false));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "showglue", 1 }, "Show GLUE flags", true));
    // Host-settable actions, fired when the HOST changes the value (0 -> 1, or to a new flag number). The
    // plugin never writes parameters itself: REAPER records plugin-initiated parameter changes as undo points.
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "clear", 1 }, "Clear live flags (0->1)", false));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "export", 1 }, "Export flags (0->1)", false));
    p.push_back (std::make_unique<AudioParameterInt> (ParameterID { "jump", 1 }, "Jump to flag #", 0, 9999, 0));
    // Step 9: nudge one flag (native, non-destructive, one undo step). Preview first, then apply the same flag.
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "nudge", 1 }, "Nudge strength", NormalisableRange<float> (0, 100, 1), 100.0f,
                                                         AudioParameterFloatAttributes().withLabel ("%")));
    p.push_back (std::make_unique<AudioParameterInt> (ParameterID { "nudgeprev", 1 }, "Preview nudge flag #", 0, 9999, 0));
    p.push_back (std::make_unique<AudioParameterInt> (ParameterID { "nudgeapply", 1 }, "Apply nudge flag #", 0, 9999, 0));
    return { p.begin(), p.end() };
}

FlagProcessor::FlagProcessor()
    : AudioProcessor (BusesProperties().withInput ("Input", juce::AudioChannelSet::stereo(), true)
                                       .withOutput ("Output", juce::AudioChannelSet::stereo(), true)),
      apvts (*this, nullptr, "TKFLAG", layout())
{
    pAnalyze = apvts.getParameter ("analyze"); pPitch = apvts.getParameter ("pitch");
    pTiming = apvts.getParameter ("timing");   pMinConf = apvts.getParameter ("minconf");
    pGrid = apvts.getParameter ("grid");       pA4 = apvts.getParameter ("a4");
    pShowLow = apvts.getParameter ("showlow"); pShowGlue = apvts.getParameter ("showglue");
    pClear = apvts.getParameter ("clear");     pExport = apvts.getParameter ("export");
    pJump = apvts.getParameter ("jump");
    pKey = apvts.getParameter ("key");
    pNudge = apvts.getParameter ("nudge"); pPrevN = apvts.getParameter ("nudgeprev"); pApplyN = apvts.getParameter ("nudgeapply");
    statusDir = juce::SystemStats::getEnvironmentVariable ("TK_FLAG_STATUS_DIR", {});
    sampleBuf.resize ((size_t) kFifoSamples);
    chunkBuf.resize ((size_t) kFifoChunks);
    mono.resize (8192);
    worker.startThread (juce::Thread::Priority::low);
    startTimerHz (10);
}

FlagProcessor::~FlagProcessor()
{
    stopTimer();
    worker.stopThread (2000);
}

bool FlagProcessor::isBusesLayoutSupported (const BusesLayout& l) const
{
    const auto in = l.getMainInputChannelSet(), out = l.getMainOutputChannelSet();
    return in == out && (in == juce::AudioChannelSet::mono() || in == juce::AudioChannelSet::stereo());
}

void FlagProcessor::prepareToPlay (double sampleRate, int samplesPerBlock)
{
    sr = sampleRate;
    if ((int) mono.size() < samplesPerBlock) mono.resize ((size_t) samplesPerBlock);  // not on the audio thread
}

// ---------------- audio thread: copy only
void FlagProcessor::pushChunk (const float* x, int n, const HostPos& pos)
{
    auto tryPush = [&]
    {
        if (sampleFifo.getFreeSpace() < n || chunkFifo.getFreeSpace() < 1) return false;
        int s1, b1, s2, b2;
        if (n > 0)
        {
            sampleFifo.prepareToWrite (n, s1, b1, s2, b2);
            std::copy (x, x + b1, sampleBuf.begin() + s1);
            if (b2 > 0) std::copy (x + b1, x + b1 + b2, sampleBuf.begin() + s2);
            sampleFifo.finishedWrite (b1 + b2);
        }
        chunkFifo.prepareToWrite (1, s1, b1, s2, b2);
        chunkBuf[(size_t) s1] = { n, sr, pos };
        chunkFifo.finishedWrite (1);
        return true;
    };
    if (tryPush()) return;
    if (isNonRealtime())  // offline render: the worker will catch up, waiting is allowed
    {
        for (int i = 0; i < 10000; ++i)
        {
            juce::Thread::sleep (1);
            if (tryPush()) return;
        }
    }
    droppedBlocks.fetch_add (1);  // a gap: the analyzer sees a time jump and starts a new segment
}

void FlagProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer&)
{
    juce::ScopedNoDenormals noDenormals;
    // Audio passes through untouched (in-place buffer, same channel layout in and out).
    const int n = buffer.getNumSamples();
    HostPos hp;
    if (auto* ph = getPlayHead())
        if (auto p = ph->getPosition())
        {
            // Offline render counts as playing (some hosts don't report the transport as playing then).
            hp.playing = p->getIsPlaying() || p->getIsRecording() || isNonRealtime();
            if (auto t = p->getTimeInSeconds()) hp.timeSec = *t; else hp.playing = false;
            const auto q = p->getPpqPosition();
            const auto b = p->getBpm();
            hp.hasPpq = q.hasValue() && b.hasValue() && *b > 0;
            if (hp.hasPpq) { hp.ppq = *q; hp.bpm = *b; }
        }
    if (pAnalyze->getValue() < 0.5f) hp.playing = false;

    if (! hp.playing)
    {
        if (wasPlaying.exchange (false)) pushChunk (nullptr, 0, hp);
        return;
    }
    wasPlaying = true;
    const int chs = std::max (1, getTotalNumInputChannels());
    const int cap = (int) mono.size();
    for (int off = 0; off < n; off += cap)
    {
        const int m = std::min (cap, n - off);
        for (int i = 0; i < m; ++i)
        {
            float s = 0;
            for (int c = 0; c < chs && c < buffer.getNumChannels(); ++c) s += buffer.getReadPointer (c)[off + i];
            mono[(size_t) i] = s / (float) chs;
        }
        HostPos at = hp;
        at.timeSec += off / sr;
        if (at.hasPpq) at.ppq += off / sr * at.bpm / 60.0;
        pushChunk (mono.data(), m, at);
    }
}

// ---------------- worker thread
void FlagProcessor::Worker::run()
{
    while (! threadShouldExit())
    {
        if (owner.drainFifo()) continue;
        // No audio for 0.3 s while a pass is open (render finished, transport stopped and the host stopped
        // calling us): end the pass so its last note and coverage are published.
        if (owner.analyzer && owner.analyzer->isActive()
            && juce::Time::getMillisecondCounterHiRes() / 1000.0 - owner.lastChunkAt > 0.3)
        {
            owner.analyzer->flush();
            owner.publish();
            continue;
        }
        wait (3);
    }
}

bool FlagProcessor::drainFifo()
{
    bool any = false;
    workerBusy = true;
    while (chunkFifo.getNumReady() > 0 && ! worker.threadShouldExit())
    {
        int s1, b1, s2, b2;
        chunkFifo.prepareToRead (1, s1, b1, s2, b2);
        const Chunk c = chunkBuf[(size_t) s1];
        chunkFifo.finishedRead (1);
        if ((int) workerTmp.size() < c.n) workerTmp.resize ((size_t) c.n);
        if (c.n > 0)
        {
            sampleFifo.prepareToRead (c.n, s1, b1, s2, b2);
            std::copy (sampleBuf.begin() + s1, sampleBuf.begin() + s1 + b1, workerTmp.begin());
            if (b2 > 0) std::copy (sampleBuf.begin() + s2, sampleBuf.begin() + s2 + b2, workerTmp.begin() + b1);
            sampleFifo.finishedRead (b1 + b2);
        }
        if (c.sr > 0 && (! analyzer || analyzer->sampleRate() != c.sr))
        {
            if (analyzer) analyzer->flush();
            analyzer = std::make_unique<Analyzer> (c.sr);
        }
        if (analyzer) analyzer->process (workerTmp.data(), c.n, c.pos);
        lastChunkAt = juce::Time::getMillisecondCounterHiRes() / 1000.0;
        any = true;
    }
    if (any) publish();
    workerBusy = false;
    return any;
}

void FlagProcessor::publish()
{
    if (analyzer)
    {
        auto notes = analyzer->takeNotes();
        auto onsets = analyzer->takeOnsets();
        auto cover = analyzer->takeCoverage();
        std::lock_guard<std::mutex> lk (outMutex);
        outNotes.insert (outNotes.end(), notes.begin(), notes.end());
        outOnsets.insert (outOnsets.end(), onsets.begin(), onsets.end());
        outCover.insert (outCover.end(), cover.begin(), cover.end());
        liveF0 = analyzer->lastF0;
        livePoly = analyzer->polyEstimate;
    }
    analyzerActive = analyzer && analyzer->isActive();  // after the results are handed over
}

// ---------------- message thread
void FlagProcessor::resolveReaper()
{
    jassert (tk::ReaperHost::onMessageThread());
    if (api.ok || ! reaper.isReaper()) return;
    api.GetSetMediaTrackInfo = reaper.get<decltype (api.GetSetMediaTrackInfo)> ("GetSetMediaTrackInfo");
    api.GetTrackName = reaper.get<decltype (api.GetTrackName)> ("GetTrackName");
    api.GetTrackGUID = reaper.get<decltype (api.GetTrackGUID)> ("GetTrackGUID");
    api.guidToString = reaper.get<decltype (api.guidToString)> ("guidToString");
    api.CountTrackMediaItems = reaper.get<decltype (api.CountTrackMediaItems)> ("CountTrackMediaItems");
    api.GetTrackMediaItem = reaper.get<decltype (api.GetTrackMediaItem)> ("GetTrackMediaItem");
    api.GetMediaItemInfo_Value = reaper.get<decltype (api.GetMediaItemInfo_Value)> ("GetMediaItemInfo_Value");
    api.GetActiveTake = reaper.get<decltype (api.GetActiveTake)> ("GetActiveTake");
    api.GetSetMediaItemInfo_String = reaper.get<decltype (api.GetSetMediaItemInfo_String)> ("GetSetMediaItemInfo_String");
    api.GetSetMediaItemTakeInfo_String = reaper.get<decltype (api.GetSetMediaItemTakeInfo_String)> ("GetSetMediaItemTakeInfo_String");
    api.SetEditCurPos2 = reaper.get<decltype (api.SetEditCurPos2)> ("SetEditCurPos2");
    api.EnumProjects = reaper.get<decltype (api.EnumProjects)> ("EnumProjects");
    api.ok = api.GetTrackName && api.GetTrackGUID && api.guidToString && api.CountTrackMediaItems && api.GetTrackMediaItem
          && api.GetMediaItemInfo_Value && api.GetActiveTake && api.GetSetMediaItemInfo_String
          && api.GetSetMediaItemTakeInfo_String && api.SetEditCurPos2 && api.EnumProjects;
    api.TakeIsMIDI = reaper.get<decltype (api.TakeIsMIDI)> ("TakeIsMIDI");
    api.MIDI_CountEvts = reaper.get<decltype (api.MIDI_CountEvts)> ("MIDI_CountEvts");
    api.MIDI_GetNote = reaper.get<decltype (api.MIDI_GetNote)> ("MIDI_GetNote");
    api.MIDI_GetProjTimeFromPPQPos = reaper.get<decltype (api.MIDI_GetProjTimeFromPPQPos)> ("MIDI_GetProjTimeFromPPQPos");
    api.MIDI_GetPPQPosFromProjQN = reaper.get<decltype (api.MIDI_GetPPQPosFromProjQN)> ("MIDI_GetPPQPosFromProjQN");
    api.TimeMap2_timeToQN = reaper.get<decltype (api.TimeMap2_timeToQN)> ("TimeMap2_timeToQN");
    api.TimeMap2_GetDividedBpmAtTime = reaper.get<decltype (api.TimeMap2_GetDividedBpmAtTime)> ("TimeMap2_GetDividedBpmAtTime");
    api.GetProjectStateChangeCount = reaper.get<decltype (api.GetProjectStateChangeCount)> ("GetProjectStateChangeCount");
    api.midiOk = api.ok && api.TakeIsMIDI && api.MIDI_CountEvts && api.MIDI_GetNote && api.MIDI_GetProjTimeFromPPQPos
              && api.MIDI_GetPPQPosFromProjQN && api.TimeMap2_timeToQN && api.TimeMap2_GetDividedBpmAtTime && api.GetProjectStateChangeCount;
}

void FlagProcessor::timerCallback()
{
    resolveReaper();
    if (api.ok)
    {
        track = reaper.getParent (1);
        project = reaper.getParent (3);
        if (track != nullptr)
        {
            char buf[512] = {};
            if (api.GetTrackName (track, buf, (int) sizeof (buf))) trackName = juce::String::fromUTF8 (buf);
            if (auto* g = api.GetTrackGUID (track)) { char gb[128] = {}; api.guidToString (g, gb); trackGuid = juce::String (gb).toUpperCase(); }
        }
    }

    // Read "idle" BEFORE collecting, so everything the worker produced before going idle is collected.
    const bool idle = ! workerBusy && ! analyzerActive && chunkFifo.getNumReady() == 0;
    collectResults();

    const float clearV = pClear->getValue(), exportV = pExport->getValue();
    const int jumpV = (int) std::lround (pJump->convertFrom0to1 (pJump->getValue()));
    if (clearV > 0.5f && lastClearV <= 0.5f) clearLive();
    if (exportV > 0.5f && lastExportV <= 0.5f) exportPending = true;
    if (jumpV != lastJumpV && jumpV > 0) jumpPending = jumpV;
    const int prevV = (int) std::lround (pPrevN->convertFrom0to1 (pPrevN->getValue()));
    const int applyV = (int) std::lround (pApplyN->convertFrom0to1 (pApplyN->getValue()));
    int prevPending = 0, applyPending = 0;
    if (prevV != lastPrevNV && prevV > 0) prevPending = prevV;
    if (applyV != lastApplyNV && applyV > 0) applyPending = applyV;
    lastPrevNV = prevV; lastApplyNV = applyV;
    lastClearV = clearV; lastExportV = exportV; lastJumpV = jumpV;
    if (exportPending && idle) { if (rowsDirty) rebuildRows(); exportFlags(); exportPending = false; }

    const double now = juce::Time::getMillisecondCounterHiRes() / 1000.0;
    if (now - midiScanAt > 0.5) { midiScanAt = now; scanMidi(); }
    {
        const int k = (int) std::lround (pKey->convertFrom0to1 (pKey->getValue()));
        if (k != lastKeyIdx) { lastKeyIdx = k; rowsDirty = true; }
    }
    if (now - sidecarCheckedAt > 2.0) { sidecarCheckedAt = now; checkSidecar(); }

    const auto fs = filterSettings();
    const bool showGlue = pShowGlue->getValue() > 0.5f;
    if (fs.pitchCents != lastFilter.pitchCents || fs.timingMs != lastFilter.timingMs || fs.minConfidence != lastFilter.minConfidence
        || fs.gridPerQuarter != lastFilter.gridPerQuarter || fs.showLowConfidence != lastFilter.showLowConfidence
        || fs.a4 != lastFilter.a4 || showGlue != lastShowGlue)
        rowsDirty = true;
    if (rowsDirty) rebuildRows();
    if (jumpPending > 0) { jumpTo (jumpPending - 1); jumpPending = 0; }
    if (prevPending > 0) previewNudge (prevPending - 1);
    if (applyPending > 0) applyNudge (applyPending - 1);
    if (statusDirty) writeStatus();
}

void FlagProcessor::collectResults()
{
    std::vector<NoteEvent> notes;
    std::vector<OnsetEvent> onsets;
    std::vector<Coverage> cover;
    {
        std::lock_guard<std::mutex> lk (outMutex);
        notes.swap (outNotes);
        onsets.swap (outOnsets);
        cover.swap (outCover);
    }
    analysing = analyzerActive.load();
    if (notes.empty() && onsets.empty() && cover.empty()) return;
    const juce::ScopedLock sl (liveLock);
    // A new pass replaces what earlier passes found in the same time range.
    for (auto& c : cover)
    {
        liveEvents.erase (std::remove_if (liveEvents.begin(), liveEvents.end(), [&] (const LiveEvent& e)
                          { return e.segment() != c.segment && e.time() >= c.t0 && e.time() < c.t1; }), liveEvents.end());
        lastCoverageEnd = c.t1;
    }
    for (auto& n : notes) { LiveEvent e; e.isNote = true; e.note = n; lookupItem (e); liveEvents.push_back (e); }
    for (auto& o : onsets) { LiveEvent e; e.isNote = false; e.onset = o; lookupItem (e); liveEvents.push_back (e); }
    if ((int) liveEvents.size() > kMaxLiveEvents)
        liveEvents.erase (liveEvents.begin(), liveEvents.begin() + (long) (liveEvents.size() - kMaxLiveEvents));
    rowsDirty = true;
}

void FlagProcessor::lookupItem (LiveEvent& e)
{
    if (! api.ok || track == nullptr) return;
    const double t = e.time() + 0.001;
    const int n = api.CountTrackMediaItems (track);
    for (int i = 0; i < n; ++i)
    {
        void* item = api.GetTrackMediaItem (track, i);
        const double pos = api.GetMediaItemInfo_Value (item, "D_POSITION"), len = api.GetMediaItemInfo_Value (item, "D_LENGTH");
        if (t < pos || t >= pos + len) continue;
        char buf[256] = {};
        if (api.GetSetMediaItemInfo_String (item, "GUID", buf, false)) e.itemGuid = juce::String (buf).toUpperCase();
        if (void* take = api.GetActiveTake (item))
        {
            char tb[256] = {};
            if (api.GetSetMediaItemTakeInfo_String (take, "GUID", tb, false)) e.takeGuid = juce::String (tb).toUpperCase();
        }
        return;
    }
}

FilterSettings FlagProcessor::filterSettings() const
{
    FilterSettings fs;
    fs.pitchCents = pPitch->convertFrom0to1 (pPitch->getValue());
    fs.timingMs = pTiming->convertFrom0to1 (pTiming->getValue());
    fs.minConfidence = pMinConf->convertFrom0to1 (pMinConf->getValue());
    const int g = juce::jlimit (0, 5, (int) std::lround (pGrid->convertFrom0to1 (pGrid->getValue())));
    fs.gridPerQuarter = kGridPerQuarter[g];
    fs.showLowConfidence = pShowLow->getValue() > 0.5f;
    fs.a4 = pA4->convertFrom0to1 (pA4->getValue());
    return fs;
}

void FlagProcessor::rebuildRows()
{
    rowsDirty = false;
    const auto fs = filterSettings();
    lastFilter = fs;
    lastShowGlue = pShowGlue->getValue() > 0.5f;
    std::vector<NoteEvent> notes;
    std::vector<OnsetEvent> onsets;
    std::vector<int> noteIdx, onsetIdx;
    {
        const juce::ScopedLock sl (liveLock);
        for (int i = 0; i < (int) liveEvents.size(); ++i)
        {
            if (liveEvents[(size_t) i].isNote) { notes.push_back (liveEvents[(size_t) i].note); noteIdx.push_back (i); }
            else { onsets.push_back (liveEvents[(size_t) i].onset); onsetIdx.push_back (i); }
        }
        const auto flags = buildFlags (notes, onsets, fs);
        rowList.clear();
        int k = 0;
        for (auto& f : flags)
        {
            Row r;
            r.id = "L" + juce::String (++k).paddedLeft ('0', 4);
            r.t0 = f.t0; r.t1 = f.t1; r.value = f.value; r.confidence = f.confidence;
            r.poly = f.poly; r.low = f.lowConfidence; r.bpm = f.bpm; r.gridPpq = f.gridPpq;
            r.trackName = trackName;
            const LiveEvent* src = nullptr;
            if (f.type == FlagType::pitch)
            {
                r.type = "pitch"; r.unit = "cents"; r.note = f.note;
                src = &liveEvents[(size_t) noteIdx[(size_t) f.index]];
                r.detail = "expected " + juce::String (noteName (f.note)) + ", measured " + fmtCents (f.value);
                if (src->note.percussive) r.detail << " (percussive)";
            }
            else
            {
                r.type = "timing"; r.unit = "ms";
                src = &liveEvents[(size_t) onsetIdx[(size_t) f.index]];
                r.detail = juce::String (f.value > 0 ? "late" : "early") + " vs grid at beat " + juce::String (f.gridPpq + 1, 2)
                         + " (" + juce::String (f.bpm, 1) + " BPM)";
                if (src->onset.fromPitch) r.detail << ", from a pitch change";
            }
            if (f.poly) r.detail << ", polyphonic: low confidence";
            r.itemGuid = src->itemGuid; r.takeGuid = src->takeGuid;
            r.source = f.poly ? "audio_poly" : "audio_mono";
            if (r.type == "pitch") { r.fixKind = "take_pitch"; r.fixAmount = std::round (-r.value) / 100.0; r.fixUnit = "semitones"; }
            else { r.fixKind = "stretch_marker"; r.fixAmount = std::round (-r.value * 10) / 10000.0; r.fixUnit = "s"; r.onsetS = src->onset.t; }
            rowList.push_back (r);
        }
    }

    // ---- MIDI rows (exact; from this track's MIDI items)
    {
        const int k = (int) std::lround (pKey->convertFrom0to1 (pKey->getValue()));
        activeKey = k == 0 ? detectedKey : k == 1 ? midi::Key {} : midi::keyFromIndex (k - 2);
        midi::Settings ms;
        ms.timingMs = fs.timingMs;
        ms.gridPerQuarter = fs.gridPerQuarter;
        ms.checkKey = k != 1;
        int m = 0;
        for (auto& f : midi::analyse (midiNotes, activeKey, ms))
        {
            Row r;
            r.id = "M" + juce::String (++m).paddedLeft ('0', 4);
            r.source = "midi";
            r.t0 = f.note->tStart; r.t1 = f.note->tEnd;
            r.value = f.value; r.confidence = f.confidence;
            r.low = f.confidence < fs.minConfidence;
            if (r.low && ! fs.showLowConfidence) continue;
            r.bpm = f.note->bpm; r.note = f.note->pitch; r.midiIndex = f.note->index;
            r.itemGuid = juce::String (f.note->itemGuid); r.takeGuid = juce::String (f.note->takeGuid);
            r.trackName = trackName;
            const auto nn = juce::String (noteName (f.note->pitch));
            if (f.type == midi::MidiFlag::offGrid)
            {
                r.type = "timing"; r.unit = "ms"; r.gridPpq = f.gridQn;
                r.detail = "MIDI " + nn + " " + (f.value > 0 ? "late" : "early") + " vs grid at beat " + juce::String (f.gridQn + 1, 2)
                         + " (exact, " + juce::String (f.note->bpm, 1) + " BPM)";
                r.fixKind = "midi_note_move"; r.fixAmount = std::round (f.fixTicks * 1000) / 1000; r.fixUnit = "ppq";
            }
            else
            {
                r.type = "out_of_key"; r.unit = "semitones"; r.gridPpq = f.note->qnStart;
                r.detail = "MIDI " + nn + " not in " + juce::String (midi::keyName (activeKey)) + (k == 0 ? " (detected)" : " (set)")
                         + ", nearest " + juce::String (noteName (f.note->pitch + f.fixSemitones));
                r.fixKind = "midi_note_pitch"; r.fixAmount = f.fixSemitones; r.fixUnit = "semitones";
            }
            rowList.push_back (r);
        }
    }
    glueDupHidden = 0;
    if (lastShowGlue)
    {
        for (auto& g : sidecarRows)
        {
            const bool dup = g.source == "midi" && std::any_of (rowList.begin(), rowList.end(), [&] (const Row& m)
                             { return ! m.glue && m.source == "midi" && m.type == g.type && std::abs (m.t0 - g.t0) < 0.002; });
            if (dup) { ++glueDupHidden; continue; }   // same note, same finding: show FLAG's own row once
            rowList.push_back (g);
        }
    }
    for (auto& r : rowList)
        if (nudgedKeys.count (r.id + "@" + juce::String (r.t0, 6) + "/" + r.type)) r.detail << " [nudged]";
    std::stable_sort (rowList.begin(), rowList.end(), [] (const Row& a, const Row& b) { return a.t0 < b.t0; });
    ++rowsVer;
    statusDirty = true;
}

// Test hook only: with TK_FLAG_STATUS_DIR set, write a small status file per track so automated tests can
// read counts without the plugin ever writing a parameter. Off (and never touched) in normal use.
void FlagProcessor::writeStatus()
{
    statusDirty = false;
    if (statusDir.isEmpty()) return;
    int nN = 0, nO = 0;
    {
        const juce::ScopedLock sl (liveLock);
        for (auto& e : liveEvents) (e.isNote ? nN : nO)++;
    }
    auto o = std::make_unique<juce::DynamicObject>();
    o->setProperty ("track_guid", trackGuid);
    o->setProperty ("shown", (int) rowList.size());
    o->setProperty ("sidecar", (int) sidecarRows.size());
    o->setProperty ("sidecar_other", sidecarOtherTracks);
    o->setProperty ("notes", nN);
    o->setProperty ("onsets", nO);
    o->setProperty ("last_jump_s", lastJumpTime);
    o->setProperty ("exports", exportCount);
    o->setProperty ("key", juce::String (midi::keyName (activeKey)));
    o->setProperty ("detected_key", juce::String (midi::keyName (detectedKey)));
    o->setProperty ("detected_key_confidence", detectedKey.confidence);
    o->setProperty ("midi_notes", (int) midiNotes.size());
    o->setProperty ("nudges", nudgeCount);
    o->setProperty ("nudge_text", nudgeText);
    o->setProperty ("nudge_last_row", lastPreviewRow + 1);
    o->setProperty ("undo_restores_kept_flags", undoRestoresKeptFlags);
    o->setProperty ("nudge_param_preview", lastPrevNV);
    o->setProperty ("nudge_param_apply", lastApplyNV);
    o->setProperty ("glue_dup_hidden", glueDupHidden);
    juce::Array<juce::var> rows;
    for (int i = 0; i < (int) rowList.size() && i < 500; ++i)
    {
        const auto& r = rowList[(size_t) i];
        auto x = std::make_unique<juce::DynamicObject>();
        x->setProperty ("i", i + 1);
        x->setProperty ("type", r.type);
        x->setProperty ("src", r.glue ? "glue" : r.source == "midi" ? "midi" : "live");
        x->setProperty ("t0", r.t0);
        x->setProperty ("value", r.value);
        x->setProperty ("fix", r.fixKind);
        x->setProperty ("item", r.itemGuid);
        rows.add (juce::var (x.release()));
    }
    o->setProperty ("rows", rows);
    std::map<juce::String, int> counts;
    for (auto& r : rowList) counts[juce::String (r.glue ? "glue_" : r.source == "midi" ? "midi_" : "audio_") + r.type]++;
    for (auto& [k, v] : counts) o->setProperty (juce::Identifier ("n_" + k), v);
    const auto name = "flag-status-" + (trackGuid.isNotEmpty() ? trackGuid.removeCharacters ("{}") : juce::String ("none")) + ".json";
    juce::File (statusDir).getChildFile (name).replaceWithText (juce::JSON::toString (juce::var (o.release()), true));
}

juce::String FlagProcessor::projectFilePath() const
{
    if (! api.ok) return {};
    char buf[4096] = {};
    if (project != nullptr)
    {
        for (int i = 0; i < 256; ++i)
        {
            buf[0] = 0;
            void* p = api.EnumProjects (i, buf, (int) sizeof (buf));
            if (p == nullptr) break;
            if (p == project) return juce::String::fromUTF8 (buf);
        }
    }
    buf[0] = 0;
    api.EnumProjects (-1, buf, (int) sizeof (buf));
    return juce::String::fromUTF8 (buf);
}

// Reads every note of this track's MIDI items (GUI thread). Re-reads only when the project changed.
void FlagProcessor::scanMidi()
{
    if (! api.midiOk || track == nullptr) return;
    const int sc = api.GetProjectStateChangeCount (project);
    if (sc == lastStateCount) return;
    lastStateCount = sc;
    std::vector<midi::Note> notes;
    const int nItems = api.CountTrackMediaItems (track);
    for (int i = 0; i < nItems; ++i)
    {
        void* item = api.GetTrackMediaItem (track, i);
        if (api.GetMediaItemInfo_Value (item, "B_MUTE") > 0.5) continue;
        void* take = api.GetActiveTake (item);
        if (take == nullptr || ! api.TakeIsMIDI (take)) continue;
        char ig[128] = {}, tg[128] = {};
        api.GetSetMediaItemInfo_String (item, "GUID", ig, false);
        api.GetSetMediaItemTakeInfo_String (take, "GUID", tg, false);
        const double pos = api.GetMediaItemInfo_Value (item, "D_POSITION"), len = api.GetMediaItemInfo_Value (item, "D_LENGTH");
        int nNotes = 0, nCc = 0, nSys = 0;
        api.MIDI_CountEvts (take, &nNotes, &nCc, &nSys);
        for (int k = 0; k < nNotes; ++k)
        {
            bool sel = false, muted = false;
            double sp = 0, ep = 0;
            int ch = 0, pitch = 0, vel = 0;
            if (! api.MIDI_GetNote (take, k, &sel, &muted, &sp, &ep, &ch, &pitch, &vel) || muted) continue;
            midi::Note n;
            n.tStart = api.MIDI_GetProjTimeFromPPQPos (take, sp);
            n.tEnd = api.MIDI_GetProjTimeFromPPQPos (take, ep);
            if (n.tStart < pos - 1e-9 || n.tStart >= pos + len) continue;  // outside the item's visible range
            n.qnStart = api.TimeMap2_timeToQN (project, n.tStart);
            n.qnEnd = api.TimeMap2_timeToQN (project, n.tEnd);
            n.bpm = api.TimeMap2_GetDividedBpmAtTime (project, n.tStart);
            n.ppqStart = sp;
            n.ticksPerQn = api.MIDI_GetPPQPosFromProjQN (take, n.qnStart + 1.0) - api.MIDI_GetPPQPosFromProjQN (take, n.qnStart);
            n.pitch = pitch; n.velocity = vel; n.channel = ch; n.index = k;
            n.itemGuid = juce::String (ig).toUpperCase().toStdString();
            n.takeGuid = juce::String (tg).toUpperCase().toStdString();
            notes.push_back (n);
        }
    }
    midiNotes.swap (notes);
    detectedKey = midi::detectKey (midiNotes);
    rowsDirty = true;
}

void FlagProcessor::checkSidecar()
{
    const auto rpp = projectFilePath();
    if (rpp.isEmpty())
    {
        if (! sidecarRows.empty()) { sidecarRows.clear(); rowsDirty = true; }
        sidecarStatus = api.ok ? "Project not saved yet: no GLUE sidecar." : "Not running in REAPER: no GLUE sidecar.";
        return;
    }
    const juce::File f = juce::File (rpp).getParentDirectory().getChildFile (juce::File (rpp).getFileNameWithoutExtension() + ".tk-analysis.json");
    if (! f.existsAsFile())
    {
        if (! sidecarRows.empty()) { sidecarRows.clear(); rowsDirty = true; }
        sidecarStatus = "No GLUE sidecar (" + f.getFileName() + ").";
        sidecarMtime = {};
        return;
    }
    if (f.getFullPathName() == sidecarPath && f.getLastModificationTime() == sidecarMtime) return;
    sidecarPath = f.getFullPathName();
    sidecarMtime = f.getLastModificationTime();
    sidecarRows.clear();
    sidecarOtherTracks = 0;
    rowsDirty = true;
    const auto v = juce::JSON::parse (f);
    if (v["format"].toString() != "tk.analysis" || (int) v["version"] != 1 || ! v["flags"].isArray())
    {
        sidecarStatus = "Sidecar " + f.getFileName() + " is not tk.analysis v1: ignored.";
        return;
    }
    for (auto& fl : *v["flags"].getArray())
    {
        const auto status = fl["status"].toString();
        if (status == "fixed" || status == "rejected") continue;
        if (! fl["track_guid"].toString().equalsIgnoreCase (trackGuid)) { ++sidecarOtherTracks; continue; }
        Row r;
        r.glue = true;
        r.id = fl["id"].toString();
        r.type = fl["type"].toString();
        r.t0 = (double) fl["time_start_s"];
        r.t1 = (double) fl["time_end_s"];
        r.value = (double) fl["deviation"]["value"];
        r.unit = fl["deviation"]["unit"].toString();
        r.confidence = (double) fl["confidence"];
        r.poly = fl["source"].toString() == "audio_poly";
        r.itemGuid = fl["item_guid"].toString();
        r.takeGuid = fl["take_guid"].toString();
        r.trackName = fl["track_name"].toString();
        juce::String d;
        if (auto* obj = fl["detail"].getDynamicObject())
            for (auto& p : obj->getProperties())
                d << (d.isEmpty() ? "" : ", ") << p.name.toString() << " " << p.value.toString();
        const auto fix = fl["suggested_fix"]["kind"].toString();
        r.fixKind = fix;
        r.fixAmount = (double) fl["suggested_fix"]["amount"];
        r.fixUnit = fl["suggested_fix"]["unit"].toString();
        if (fl["suggested_fix"].hasProperty ("midi_note_index")) r.midiIndex = (int) fl["suggested_fix"]["midi_note_index"];
        r.source = fl["source"].toString();
        if (fl["detail"].hasProperty ("onset_s")) r.onsetS = (double) fl["detail"]["onset_s"];
        if (fix.isNotEmpty() && fix != "none") d << (d.isEmpty() ? "" : "; ") << "fix: " << fix;
        r.detail = d;
        sidecarRows.push_back (r);
    }
    sidecarStatus = "GLUE sidecar: " + juce::String ((int) sidecarRows.size()) + " flag(s) for this track"
                  + (sidecarOtherTracks ? " (" + juce::String (sidecarOtherTracks) + " on other tracks)" : juce::String())
                  + ", generated " + v["generated"].toString() + ".";
}

void FlagProcessor::jumpTo (int i)
{
    jassert (tk::ReaperHost::onMessageThread());
    if (i < 0 || i >= (int) rowList.size() || ! api.ok) return;
    api.SetEditCurPos2 (project, rowList[(size_t) i].t0, true, true);
    lastJumpTime = rowList[(size_t) i].t0;
    statusDirty = true;
}

void FlagProcessor::clearLive()
{
    {
        const juce::ScopedLock sl (liveLock);
        liveEvents.clear();
    }
    rowsDirty = true;
}

juce::File FlagProcessor::exportFlags()
{
    if (rowsDirty) rebuildRows();
    const auto guid = trackGuid.isNotEmpty() ? trackGuid : kNoGuid;
    const auto rpp = projectFilePath();
    const juce::String stem = rpp.isNotEmpty() ? juce::File (rpp).getFileNameWithoutExtension() : juce::String ("unsaved");
    const juce::File dir = rpp.isNotEmpty() ? juce::File (rpp).getParentDirectory()
                                            : juce::File::getSpecialLocation (juce::File::userApplicationDataDirectory).getChildFile ("ReaperToolkit/flag-exports");
    dir.createDirectory();
    const juce::File out = dir.getChildFile (stem + ".tk-flags." + guid.removeCharacters ("{}") + ".json");

    const auto fs = filterSettings();
    auto root = std::make_unique<juce::DynamicObject>();
    root->setProperty ("format", "tk.analysis");
    root->setProperty ("version", 1);
    root->setProperty ("generated", juce::Time::getCurrentTime().toISO8601 (true));
    root->setProperty ("generator", "flag-plugin 0.1.0 (core v" + juce::String (kCoreVersion) + ")");
    auto proj = std::make_unique<juce::DynamicObject>();
    proj->setProperty ("path", rpp.isNotEmpty() ? rpp.replaceCharacter ('\\', '/') : juce::String ("(unsaved)"));
    root->setProperty ("project", juce::var (proj.release()));
    auto settings = std::make_unique<juce::DynamicObject>();
    settings->setProperty ("pitch_cents", fs.pitchCents);
    settings->setProperty ("timing_ms", fs.timingMs);
    settings->setProperty ("min_confidence", fs.minConfidence);
    root->setProperty ("settings", juce::var (settings.release()));
    juce::Array<juce::var> flags;
    for (auto& r : rowList)
    {
        if (r.glue) continue;
        auto f = std::make_unique<juce::DynamicObject>();
        f->setProperty ("id", r.id);
        f->setProperty ("track_guid", guid);
        if (r.trackName.isNotEmpty()) f->setProperty ("track_name", r.trackName);
        if (r.itemGuid.isNotEmpty()) f->setProperty ("item_guid", r.itemGuid);
        if (r.takeGuid.isNotEmpty()) f->setProperty ("take_guid", r.takeGuid);
        f->setProperty ("time_start_s", std::max (0.0, r.t0));
        f->setProperty ("time_end_s", std::max (0.0, r.t1));
        f->setProperty ("type", r.type);
        f->setProperty ("source", r.source.isNotEmpty() ? r.source : juce::String (r.poly ? "audio_poly" : "audio_mono"));
        auto dev = std::make_unique<juce::DynamicObject>();
        dev->setProperty ("value", std::round (r.value * 100) / 100);
        dev->setProperty ("unit", r.unit);
        f->setProperty ("deviation", juce::var (dev.release()));
        f->setProperty ("confidence", std::round (r.confidence * 1000) / 1000);
        auto det = std::make_unique<juce::DynamicObject>();
        if (r.type == "pitch" || r.source == "midi") det->setProperty (r.type == "pitch" ? "expected_note" : "note", juce::String (noteName (r.note)));
        if (r.gridPpq >= 0) det->setProperty (r.type == "timing" ? "grid_ppq" : "start_ppq", r.gridPpq);
        if (r.type == "out_of_key") det->setProperty ("key", juce::String (midi::keyName (activeKey)));
        det->setProperty ("bpm", r.bpm);
        det->setProperty ("low_confidence", r.low);
        det->setProperty ("text", r.detail);
        f->setProperty ("detail", juce::var (det.release()));
        auto fix = std::make_unique<juce::DynamicObject>();
        fix->setProperty ("kind", r.fixKind.isNotEmpty() ? r.fixKind : juce::String ("none"));
        if (r.fixKind.isNotEmpty()) { fix->setProperty ("amount", r.fixAmount); fix->setProperty ("unit", r.fixUnit); }
        if (r.midiIndex >= 0) fix->setProperty ("midi_note_index", r.midiIndex);
        f->setProperty ("suggested_fix", juce::var (fix.release()));
        f->setProperty ("status", "open");
        flags.add (juce::var (f.release()));
    }
    root->setProperty ("flags", flags);
    const bool ok = out.replaceWithText (juce::JSON::toString (juce::var (root.release())));
    lastExport = ok ? out.getFullPathName() : juce::String();
    if (ok) { ++exportCount; statusDirty = true; }
    return ok ? out : juce::File();
}

juce::String FlagProcessor::statusText() const
{
    juce::String s = analysing ? "Analysing playback" : "Idle: press play to analyse";
    const double f0 = liveF0.load();
    if (analysing && f0 > 0) s << " | " << juce::String (f0, 1) << " Hz";
    int nN = 0, nO = 0;
    {
        const juce::ScopedLock sl (liveLock);
        for (auto& e : liveEvents) (e.isNote ? nN : nO)++;
    }
    s << " | " << nN << " notes, " << nO << " onsets";
    if (livePoly.load() > 0.5) s << " | sounds polyphonic (low confidence)";
    if (const int d = droppedBlocks.load()) s << " | " << d << " blocks dropped";
    if (! midiNotes.empty())
        s << " | MIDI: " << (int) midiNotes.size() << " notes, key " << midi::keyName (activeKey)
          << (lastKeyIdx == 0 ? " (detected, conf. " + juce::String (detectedKey.confidence, 2) + ")" : juce::String());
    if (lastExport.isNotEmpty()) s << " | exported " << juce::File (lastExport).getFileName();
    return s;
}

// ---------------- state
void FlagProcessor::getStateInformation (juce::MemoryBlock& dest)
{
    auto state = apvts.copyState();
    std::unique_ptr<juce::XmlElement> xml (state.createXml());
    auto* live = xml->createNewChildElement ("LIVE");
    live->setAttribute ("instance", instanceId);
    {
        const juce::ScopedLock sl (liveLock);
        for (auto& e : liveEvents)
        {
            auto* x = live->createNewChildElement (e.isNote ? "N" : "O");
            if (e.isNote)
            {
                auto& n = e.note;
                x->setAttribute ("t0", n.t0); x->setAttribute ("t1", n.t1); x->setAttribute ("ppq", n.ppq0);
                x->setAttribute ("bpm", n.bpm); x->setAttribute ("g", n.hasGrid); x->setAttribute ("m", n.midi);
                x->setAttribute ("sp", n.spreadCents); x->setAttribute ("ap", n.aperiodicity);
                x->setAttribute ("poly", n.poly); x->setAttribute ("perc", n.percussive); x->setAttribute ("c", n.confidence);
            }
            else
            {
                auto& o = e.onset;
                x->setAttribute ("t", o.t); x->setAttribute ("ppq", o.ppq); x->setAttribute ("bpm", o.bpm);
                x->setAttribute ("g", o.hasGrid); x->setAttribute ("s", o.strengthDb); x->setAttribute ("fp", o.fromPitch);
                x->setAttribute ("poly", o.poly); x->setAttribute ("c", o.confidence);
            }
            if (e.itemGuid.isNotEmpty()) x->setAttribute ("item", e.itemGuid);
            if (e.takeGuid.isNotEmpty()) x->setAttribute ("take", e.takeGuid);
        }
    }
    copyXmlToBinary (*xml, dest);
}

void FlagProcessor::setStateInformation (const void* data, int size)
{
    std::unique_ptr<juce::XmlElement> xml (getXmlFromBinary (data, size));
    if (xml == nullptr) return;
    std::vector<LiveEvent> restored;
    bool keepCurrent = false;
    if (auto* live = xml->getChildByName ("LIVE"); live != nullptr && live->getStringAttribute ("instance") == instanceId)
    {
        keepCurrent = true;   // undo/redo inside this session: keep today's flags, restore only the parameters
        ++undoRestoresKeptFlags;
        xml->removeChildElement (live, true);
    }
    if (auto* live = xml->getChildByName ("LIVE"))
    {
        for (auto* x : live->getChildIterator())
        {
            LiveEvent e;
            e.isNote = x->hasTagName ("N");
            if (e.isNote)
            {
                auto& n = e.note;
                n.t0 = x->getDoubleAttribute ("t0"); n.t1 = x->getDoubleAttribute ("t1"); n.ppq0 = x->getDoubleAttribute ("ppq");
                n.bpm = x->getDoubleAttribute ("bpm", 120); n.hasGrid = x->getBoolAttribute ("g"); n.midi = x->getDoubleAttribute ("m");
                n.nearest = (int) std::lround (n.midi); n.cents = (n.midi - n.nearest) * 100;
                n.spreadCents = x->getDoubleAttribute ("sp"); n.aperiodicity = x->getDoubleAttribute ("ap");
                n.poly = x->getBoolAttribute ("poly"); n.percussive = x->getBoolAttribute ("perc"); n.confidence = x->getDoubleAttribute ("c");
                n.segment = 0;
            }
            else
            {
                auto& o = e.onset;
                o.t = x->getDoubleAttribute ("t"); o.ppq = x->getDoubleAttribute ("ppq"); o.bpm = x->getDoubleAttribute ("bpm", 120);
                o.hasGrid = x->getBoolAttribute ("g"); o.strengthDb = x->getDoubleAttribute ("s"); o.fromPitch = x->getBoolAttribute ("fp");
                o.poly = x->getBoolAttribute ("poly"); o.confidence = x->getDoubleAttribute ("c");
                o.segment = 0;
            }
            e.itemGuid = x->getStringAttribute ("item");
            e.takeGuid = x->getStringAttribute ("take");
            restored.push_back (e);
        }
        xml->removeChildElement (live, true);
    }
    if (xml->hasTagName (apvts.state.getType()))
        apvts.replaceState (juce::ValueTree::fromXml (*xml));
    // Restored action parameters must not fire.
    lastClearV = pClear->getValue();
    lastExportV = pExport->getValue();
    lastJumpV = (int) std::lround (pJump->convertFrom0to1 (pJump->getValue()));
    lastPrevNV = (int) std::lround (pPrevN->convertFrom0to1 (pPrevN->getValue()));
    lastApplyNV = (int) std::lround (pApplyN->convertFrom0to1 (pApplyN->getValue()));
    if (! keepCurrent)
    {
        const juce::ScopedLock sl (liveLock);
        liveEvents.swap (restored);
    }
    rowsDirty = true;
}

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new FlagProcessor(); }
