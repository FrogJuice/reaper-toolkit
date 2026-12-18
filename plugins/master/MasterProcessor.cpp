#include "MasterProcessor.h"
#include "MasterEditor.h"

using namespace tk::master;

juce::AudioProcessorValueTreeState::ParameterLayout MasterProcessor::layout()
{
    using namespace juce;
    std::vector<std::unique_ptr<RangedAudioParameter>> p;
    p.push_back (std::make_unique<AudioParameterInt> (ParameterID { "profile", 1 }, "Profile #", 0, 63, 0));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "learn", 1 }, "Learn input", false));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "apply", 1 }, "Apply match", false));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "refine", 1 }, "Refine loudness", false));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "eq", 1 }, "EQ amount", NormalisableRange<float> (0, 100, 1), 100.0f,
                                                         AudioParameterFloatAttributes().withLabel ("%")));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "width", 1 }, "Width amount", NormalisableRange<float> (0, 100, 1), 100.0f,
                                                         AudioParameterFloatAttributes().withLabel ("%")));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "ceiling", 1 }, "Ceiling", NormalisableRange<float> (-6, 0, 0.1f), -1.0f,
                                                         AudioParameterFloatAttributes().withLabel ("dBTP")));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "trim", 1 }, "Output trim", NormalisableRange<float> (-12, 12, 0.1f), 0.0f,
                                                         AudioParameterFloatAttributes().withLabel ("dB")));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "ab", 1 }, "A/B bypass", false));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "levelmatch", 1 }, "Level-match for A/B", false));
    p.push_back (std::make_unique<AudioParameterInt> (ParameterID { "status", 1 }, "Status", 0, 3, 0));
    p.push_back (std::make_unique<AudioParameterBool> (ParameterID { "glue", 1 }, "Learn from GLUE mix analysis (0->1)", false));
    // v1.1: dynamics match + tunable colour (glue compressor, saturation, exciter). Colour is off by default.
    auto pct = [] { return AudioParameterFloatAttributes().withLabel ("%"); };
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "dyn", 2 }, "Dynamics match", NormalisableRange<float> (0, 100, 1), 100.0f, pct()));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "gluecomp", 2 }, "Glue", NormalisableRange<float> (0, 100, 1), 0.0f, pct()));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "sat", 2 }, "Saturation", NormalisableRange<float> (0, 100, 1), 0.0f, pct()));
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "excite", 2 }, "Excite", NormalisableRange<float> (0, 100, 1), 0.0f, pct()));
    NormalisableRange<float> hz (1000, 12000, 10);
    hz.setSkewForCentre (4000);
    p.push_back (std::make_unique<AudioParameterFloat> (ParameterID { "excitefreq", 2 }, "Excite from", hz, 5000.0f,
                                                         AudioParameterFloatAttributes().withLabel ("Hz")));
    return { p.begin(), p.end() };
}

MasterProcessor::MasterProcessor()
    : AudioProcessor (BusesProperties().withInput ("Input", juce::AudioChannelSet::stereo(), true)
                                       .withOutput ("Output", juce::AudioChannelSet::stereo(), true)),
      apvts (*this, nullptr, "TKMASTER", layout())
{
    pProfile = apvts.getParameter ("profile"); pLearn = apvts.getParameter ("learn");
    pApply = apvts.getParameter ("apply");     pRefine = apvts.getParameter ("refine");
    pEq = apvts.getParameter ("eq");           pWidth = apvts.getParameter ("width");
    pCeil = apvts.getParameter ("ceiling");    pTrim = apvts.getParameter ("trim");
    pAb = apvts.getParameter ("ab");           pStatus = apvts.getParameter ("status");
    pLevel = apvts.getParameter ("levelmatch");
    pGlue = apvts.getParameter ("glue");
    pDyn = apvts.getParameter ("dyn");         pGlueComp = apvts.getParameter ("gluecomp");
    pSat = apvts.getParameter ("sat");         pExcite = apvts.getParameter ("excite");
    pExciteHz = apvts.getParameter ("excitefreq");
    rescanProfiles();
    startTimerHz (20);
}

MasterProcessor::~MasterProcessor() { stopTimer(); }

bool MasterProcessor::isBusesLayoutSupported (const BusesLayout& l) const
{
    return l.getMainInputChannelSet() == juce::AudioChannelSet::stereo()
        && l.getMainOutputChannelSet() == juce::AudioChannelSet::stereo();
}

void MasterProcessor::prepareToPlay (double sampleRate, int samplesPerBlock)
{
    // Hosts re-prepare at the start of playback/render; keep Learn/Refine running across that.
    const bool keepLearn = learnActive.load(), keepRefine = refineActive.load();
    prepared = false;
    learnActive = false; refineActive = false;
    while (inBusy.load() || outBusy.load()) juce::Thread::yield();
    if (! inAn || anRate != sampleRate)
    {
        inAn = std::make_unique<tk::analysis::StreamingAnalyzer> (sampleRate, 2);
        outAn = std::make_unique<tk::analysis::StreamingAnalyzer> (sampleRate, 2);
        anRate = sampleRate;
    }
    learnActive = keepLearn; refineActive = keepRefine;
    // A match learned at another sample rate keeps its band curves (they are frequency based).
    engine.prepareWith (sampleRate, samplesPerBlock, &match);
    pushEngineParams();
    setLatencySamples (engine.latency());
    prepared = true;
}

void MasterProcessor::processBlock (juce::AudioBuffer<float>& buf, juce::MidiBuffer&)
{
    juce::ScopedNoDenormals nd;
    if (! prepared.load() || buf.getNumChannels() < 2) return;
    const int n = buf.getNumSamples();
    if (learnActive.load())
    {
        inBusy = true;
        if (learnActive.load())
        {
            if (learnReset.exchange (false)) inAn->reset();
            const float* ch[2] = { buf.getReadPointer (0), buf.getReadPointer (1) };
            inAn->process (ch, n);
        }
        inBusy = false;
    }
    engine.process (buf);
    if (refineActive.load())
    {
        outBusy = true;
        if (refineActive.load())
        {
            if (refineReset.exchange (false)) outAn->reset();
            const float* ch[2] = { buf.getReadPointer (0), buf.getReadPointer (1) };
            outAn->process (ch, n);
        }
        outBusy = false;
    }
}

// ------------------------------------------------------------------ message thread
void MasterProcessor::rescanProfiles()
{
    profiles = listProfiles();
    if (profileFileName.isNotEmpty())
        for (int i = 0; i < profiles.size(); ++i)
            if (profiles[i].getFileName() == profileFileName)
            {
                pProfile->setValueNotifyingHost (pProfile->convertTo0to1 ((float) i));
                loadedProfileIdx = -1;
            }
}

void MasterProcessor::loadProfileIndex (int idx)
{
    loadedProfileIdx = idx;
    if (idx < 0 || idx >= profiles.size())
    {
        profile = {};
        status = profiles.isEmpty() ? "No profiles found in " + profilesDirectory().getFullPathName()
                                    : "Profile #" + juce::String (idx) + " does not exist";
        return;
    }
    juce::String err;
    profile = loadProfile (profiles[idx], &err);
    profileFileName = profiles[idx].getFileName();
    status = profile.valid ? "Profile: " + profile.name : err;
}

void MasterProcessor::setStatus (Status s, const juce::String& text)
{
    status = text;
    pStatus->setValueNotifyingHost (pStatus->convertTo0to1 ((float) s));
}

MatchSettings MasterProcessor::settingsFromParams() const
{
    MatchSettings s;
    s.eqAmount = pEq->convertFrom0to1 (pEq->getValue()) / 100.0;
    s.widthAmount = pWidth->convertFrom0to1 (pWidth->getValue()) / 100.0;
    s.dynAmount = pDyn->convertFrom0to1 (pDyn->getValue()) / 100.0;
    return s;
}

void MasterProcessor::pushEngineParams()
{
    engine.setCeilingDb (pCeil->convertFrom0to1 (pCeil->getValue()));
    engine.setTrimDb (refineTrim + pTrim->convertFrom0to1 (pTrim->getValue()));
    engine.setBypass (pAb->getValue() > 0.5f);
    // Level-match: turn the processed signal down to the input loudness (measured if refined, else target).
    double comp = 0;
    if (match.valid && pLevel->getValue() > 0.5f)
        comp = std::min (0.0, match.inputLufs - ((lastOutLufs ? *lastOutLufs : match.targetLufs)
                                                  + pTrim->convertFrom0to1 (pTrim->getValue())));
    engine.setOutputCompDb (comp);
    const double glue = pGlueComp->convertFrom0to1 (pGlueComp->getValue()) / 100.0;
    if (glue != lastGlueAmt || ! match.valid != ! lastGlueMatchValid)
    {
        glueMakeupDb = -predictGlueDeltaDb (match, glue);   // histogram-based estimate; Refine measures the rest
        lastGlueAmt = glue; lastGlueMatchValid = match.valid;
    }
    engine.setGlue (glue, glueMakeupDb);
    engine.setSaturation (pSat->convertFrom0to1 (pSat->getValue()) / 100.0);
    engine.setExciter (pExcite->convertFrom0to1 (pExcite->getValue()) / 100.0, pExciteHz->convertFrom0to1 (pExciteHz->getValue()));
}

void MasterProcessor::finishLearn()
{
    learnActive = false;
    const auto t0 = juce::Time::getMillisecondCounter();
    while (inBusy.load() && juce::Time::getMillisecondCounter() - t0 < 200) juce::Thread::yield();
    auto st = inAn->computeStats();
    if (! st.integratedLufs) { setStatus (idle, "Learn heard no audio. Play the song while Learn is on."); return; }
    inStats = st;
    setStatus (learned, juce::String::formatted ("Learned %.1f s, %.1f LUFS. Press Apply.", st.samples / st.sampleRate, *st.integratedLufs));
}

void MasterProcessor::applyMatch()
{
    if (! inStats) { setStatus (idle, "Nothing learned yet: turn Learn on and play the song."); return; }
    if (! profile.valid) { setStatus (learned, "Choose a valid profile first."); return; }
    match = computeMatch (*inStats, profile, settingsFromParams());
    if (! match.valid) { setStatus (learned, "Could not match (input must be stereo with audio)."); return; }
    refineTrim = 0; lastOutLufs.reset();
    engine.setMatch (match);
    lastGlueAmt = -1;                                   // makeup depends on the match
    pushEngineParams();
    lastEq = pEq->getValue(); lastWidth = pWidth->getValue(); lastDyn = pDyn->getValue();
    setStatus (matched, juce::String::formatted ("Matched to %s: gain %+.1f dB%s. Refine: turn Refine on and play again.",
                                                 profile.name.toRawUTF8(), match.gainDb,
                                                 match.dynRatio > 1.0 ? juce::String::formatted (", dynamics %.2f:1", match.dynRatio).toRawUTF8() : ""));
}

void MasterProcessor::triggerApply() { pApply->setValueNotifyingHost (1.0f); }

void MasterProcessor::finishRefine()
{
    refineActive = false;
    const auto t0 = juce::Time::getMillisecondCounter();
    while (outBusy.load() && juce::Time::getMillisecondCounter() - t0 < 200) juce::Thread::yield();
    auto st = outAn->computeStats();
    if (! st.integratedLufs || ! match.valid) { setStatus (matched, "Refine heard no audio."); return; }
    const double manual = pTrim->convertFrom0to1 (pTrim->getValue());
    const double err = (match.targetLufs + manual) - *st.integratedLufs;
    refineTrim += err;
    lastOutLufs = *st.integratedLufs + err;
    pushEngineParams();
    setStatus (refined, juce::String::formatted ("Refined: measured %.2f LUFS, trim %+.2f dB -> target %.1f LUFS.",
                                                 *st.integratedLufs, refineTrim, match.targetLufs + manual));
}

juce::String MasterProcessor::projectFilePath() const
{
    jassert (tk::ReaperHost::onMessageThread());
    auto EnumProjects = reaper.get<void* (*) (int, char*, int)> ("EnumProjects");
    if (EnumProjects == nullptr) return {};
    void* proj = reaper.getParent (3);
    char buf[4096] = {};
    for (int i = 0; proj != nullptr && i < 256; ++i)
    {
        buf[0] = 0;
        void* p = EnumProjects (i, buf, (int) sizeof (buf));
        if (p == nullptr) break;
        if (p == proj) return juce::String::fromUTF8 (buf);
    }
    buf[0] = 0;
    EnumProjects (-1, buf, (int) sizeof (buf));
    return juce::String::fromUTF8 (buf);
}

void MasterProcessor::requestGlueMix()
{
    const auto rpp = projectFilePath();
    if (! reaper.isReaper()) { setStatus (idle, "GLUE analysis needs REAPER."); return; }
    if (rpp.isEmpty()) { setStatus (idle, "Save the project first: GLUE's analysis is stored next to the .rpp."); return; }
    const juce::File f (rpp);
    glueSidecar = f.getParentDirectory().getChildFile (f.getFileNameWithoutExtension() + ".tk-analysis.json");
    glueReqId = juce::Uuid().toDashedString();
    auto o = std::make_unique<juce::DynamicObject>();
    o->setProperty ("format", "tk.request");
    o->setProperty ("version", 1);
    o->setProperty ("request", "mix_analysis");
    o->setProperty ("id", glueReqId);
    o->setProperty ("from", "TK Master");
    o->setProperty ("time", juce::Time::getCurrentTime().toISO8601 (true));
    const auto req = f.getParentDirectory().getChildFile (f.getFileNameWithoutExtension() + ".tk-request.json");
    if (! req.replaceWithText (juce::JSON::toString (juce::var (o.release()))))
    { setStatus (idle, "Could not write " + req.getFullPathName()); glueReqId = {}; return; }
    glueReqAt = juce::Time::getMillisecondCounterHiRes() / 1000.0;
    setStatus (idle, "Asked GLUE for a full-mix analysis. Waiting for GLUE (run: python -m tk_glue.watch)...");
}

void MasterProcessor::pollGlueMix()
{
    if (glueReqId.isEmpty()) return;
    const double now = juce::Time::getMillisecondCounterHiRes() / 1000.0;
    if (now - gluePolledAt < 0.5) return;
    gluePolledAt = now;
    if (now - glueReqAt > 600)
    {
        glueReqId = {};
        setStatus (idle, "GLUE didn't answer within 10 minutes. Is 'python -m tk_glue.watch' running with the bridge?");
        return;
    }
    if (! glueSidecar.existsAsFile()) return;
    const auto v = juce::JSON::parse (glueSidecar);
    if (v["mix_request_id"].toString() != glueReqId) return;   // not answered yet (or an older analysis)
    juce::String err;
    auto st = tk::master::trackStatsFromJson (v["mix_stats"], &err);
    glueReqId = {};
    if (! st || ! st->integratedLufs) { setStatus (idle, "GLUE's mix analysis was unusable: " + err); return; }
    inStats = st;
    setStatus (learned, juce::String::formatted ("Learned from GLUE's full-mix analysis (%.1f s, %.1f LUFS). Press Apply.",
                                                 st->samples / st->sampleRate, *st->integratedLufs));
}

void MasterProcessor::timerCallback()
{
    {
        const float g = pGlue->getValue();
        if (g > 0.5f && lastGlueV <= 0.5f) requestGlueMix();
        lastGlueV = g;
        pollGlueMix();
    }
    const int idx = (int) pProfile->convertFrom0to1 (pProfile->getValue());
    if (idx != loadedProfileIdx) loadProfileIndex (idx);

    const bool learn = pLearn->getValue() > 0.5f;
    if (learn && ! wasLearn && prepared.load())
    {
        learnReset = true; learnActive = true;
        setStatus (idle, "Learning... play the whole song (or the loudest representative part), then turn Learn off.");
    }
    if (! learn && wasLearn && learnActive.load()) finishLearn();
    wasLearn = learn;

    if (pApply->getValue() > 0.5f)
    {
        pApply->setValueNotifyingHost (0.0f);
        applyMatch();
    }

    const bool refine = pRefine->getValue() > 0.5f;
    if (refine && ! wasRefine && prepared.load())
    {
        if (! match.valid) setStatus (idle, "Apply a match before refining.");
        else { refineReset = true; refineActive = true; status = "Refining... play the song again, then turn Refine off."; }
    }
    if (! refine && wasRefine && refineActive.load()) finishRefine();
    wasRefine = refine;

    // Re-match automatically (debounced) when EQ/width amounts change after a match.
    if (match.valid && (pEq->getValue() != lastEq || pWidth->getValue() != lastWidth || pDyn->getValue() != lastDyn))
    {
        const double now = juce::Time::getMillisecondCounterHiRes();
        if (paramChangeAt == 0) paramChangeAt = now;
        else if (now - paramChangeAt > 300)
        {
            paramChangeAt = 0;
            const double keepTrim = refineTrim;
            const auto keepOut = lastOutLufs;
            applyMatch();
            refineTrim = keepTrim; lastOutLufs = keepOut;   // keep the measured trim; refine again for precision
            pushEngineParams();
        }
    }
    pushEngineParams();
}

// ------------------------------------------------------------------ state
static juce::String joinBands (const BandArray& x)
{
    juce::StringArray s;
    for (double v : x) s.add (juce::String (v, 6));
    return s.joinIntoString (",");
}

static bool splitBands (const juce::String& txt, BandArray& out)
{
    auto parts = juce::StringArray::fromTokens (txt, ",", "");
    if (parts.size() != kBands) return false;
    for (int i = 0; i < kBands; ++i) out[(size_t) i] = parts[i].getDoubleValue();
    return true;
}

void MasterProcessor::getStateInformation (juce::MemoryBlock& dest)
{
    auto state = apvts.copyState();
    auto xml = state.createXml();
    auto* m = xml->createNewChildElement ("Match");
    m->setAttribute ("profileFile", profileFileName);
    m->setAttribute ("valid", match.valid);
    if (match.valid)
    {
        m->setAttribute ("mid", joinBands (match.midDb));
        m->setAttribute ("side", joinBands (match.sideDb));
        m->setAttribute ("gainDb", match.gainDb);
        m->setAttribute ("inputLufs", match.inputLufs);
        m->setAttribute ("targetLufs", match.targetLufs);
        m->setAttribute ("eqDelta", match.eqLoudnessDeltaDb);
        m->setAttribute ("dynThreshold", match.dynThresholdDb);
        m->setAttribute ("dynRatio", match.dynRatio);
        m->setAttribute ("dynDelta", match.dynLoudnessDeltaDb);
        m->setAttribute ("inSpread", match.inputSpreadLu);
        m->setAttribute ("profSpread", match.profileSpreadLu);
        {
            juce::StringArray h;
            for (auto c : match.stHist) h.add (juce::String (c));
            m->setAttribute ("stHist", h.joinIntoString (","));
        }
        m->setAttribute ("refineTrim", refineTrim);
        if (lastOutLufs) m->setAttribute ("outLufs", *lastOutLufs);
    }
    copyXmlToBinary (*xml, dest);
}

void MasterProcessor::setStateInformation (const void* data, int size)
{
    auto xml = getXmlFromBinary (data, size);
    if (! xml) return;
    if (auto* m = xml->getChildByName ("Match"))
    {
        profileFileName = m->getStringAttribute ("profileFile");
        MatchResult r;
        if (m->getBoolAttribute ("valid") && splitBands (m->getStringAttribute ("mid"), r.midDb)
            && splitBands (m->getStringAttribute ("side"), r.sideDb))
        {
            r.gainDb = m->getDoubleAttribute ("gainDb");
            r.inputLufs = m->getDoubleAttribute ("inputLufs");
            r.targetLufs = m->getDoubleAttribute ("targetLufs");
            r.eqLoudnessDeltaDb = m->getDoubleAttribute ("eqDelta");
            // v1.1 fields (absent in v1 states: the dynamics stay off until the match is applied again)
            r.dynThresholdDb = m->getDoubleAttribute ("dynThreshold", 0.0);
            r.dynRatio = m->getDoubleAttribute ("dynRatio", 1.0);
            r.dynLoudnessDeltaDb = m->getDoubleAttribute ("dynDelta", 0.0);
            r.inputSpreadLu = m->getDoubleAttribute ("inSpread", 0.0);
            r.profileSpreadLu = m->getDoubleAttribute ("profSpread", 0.0);
            auto h = juce::StringArray::fromTokens (m->getStringAttribute ("stHist"), ",", "");
            if (h.size() == 70)
                for (int i = 0; i < 70; ++i) r.stHist[(size_t) i] = h[i].getLargeIntValue();
            r.valid = true;
            refineTrim = m->getDoubleAttribute ("refineTrim");
            if (m->hasAttribute ("outLufs")) lastOutLufs = m->getDoubleAttribute ("outLufs");
        }
        match = r;
        xml->removeChildElement (m, true);
    }
    apvts.replaceState (juce::ValueTree::fromXml (*xml));
    wasLearn = pLearn->getValue() > 0.5f;
    wasRefine = pRefine->getValue() > 0.5f;
    lastEq = pEq->getValue(); lastWidth = pWidth->getValue(); lastDyn = pDyn->getValue();
    lastGlueAmt = -1;
    rescanProfiles();
    if (prepared.load()) engine.setMatch (match);
    pushEngineParams();
    if (match.valid) status = juce::String::formatted ("Restored match (gain %+.1f dB, trim %+.2f dB).", match.gainDb, refineTrim);
}

juce::AudioProcessorEditor* MasterProcessor::createEditor() { return new MasterEditor (*this); }

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new MasterProcessor(); }
