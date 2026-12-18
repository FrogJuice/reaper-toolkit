#pragma once
#include <juce_audio_processors/juce_audio_processors.h>
#include <juce_audio_utils/juce_audio_utils.h>
#include "MasterCore.h"
#include "tk_reaper_host.h"

#include <atomic>
#include <memory>

// MASTER v1 plugin. Workflow: pick a profile -> Learn (play the song) -> Apply -> Refine (play again) -> done.
// The audio thread only runs the engine and (while learning/refining) the allocation-free analyzer.
// Everything else (profile I/O, stats, match, FIR design) runs on the message thread in a 20 Hz timer.
class MasterProcessor : public juce::AudioProcessor, private juce::Timer
{
public:
    enum Status { idle = 0, learned = 1, matched = 2, refined = 3 };

    MasterProcessor();
    ~MasterProcessor() override;

    void prepareToPlay (double sampleRate, int samplesPerBlock) override;
    void releaseResources() override {}
    bool isBusesLayoutSupported (const BusesLayout&) const override;
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override;

    juce::AudioProcessorEditor* createEditor() override;
    bool hasEditor() const override { return true; }

    const juce::String getName() const override { return "TK Master"; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    double getTailLengthSeconds() const override { return 0.2; }

    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return {}; }
    void changeProgramName (int, const juce::String&) override {}

    void getStateInformation (juce::MemoryBlock&) override;
    void setStateInformation (const void*, int) override;

    // ---- message-thread API for the editor
    juce::AudioProcessorValueTreeState apvts;
    const juce::Array<juce::File>& profileFiles() const { return profiles; }
    void rescanProfiles();
    const tk::master::Profile& currentProfile() const { return profile; }
    const tk::master::MatchResult& currentMatch() const { return match; }
    std::optional<double> inputLufs() const { return inStats ? inStats->integratedLufs : std::nullopt; }
    std::optional<double> refinedOutputLufs() const { return lastOutLufs; }
    double refineTrimDb() const { return refineTrim; }
    double gainReductionDb() const { return engine.gainReductionDb(); }
    double dynGainReductionDb() const { return engine.dynGainReductionDb(); }
    double glueGainReductionDb() const { return engine.glueGainReductionDb(); }
    double glueMakeup() const { return glueMakeupDb; }
    juce::String statusText() const { return status; }
    int latencySamples() const { return getLatencySamples(); }
    void triggerApply();
    // Step 9: ask GLUE for a full-mix analysis (writes <project>.tk-request.json; GLUE's watcher answers through the
    // sidecar's mix_stats). The plugin never runs Python and never talks to REAPER over a network.
    void requestGlueMix();
    juce::VST3ClientExtensions* getVST3ClientExtensions() override { return &ext; }

private:
    void pollGlueMix();
    juce::String projectFilePath() const;
    struct Ext final : juce::VST3ClientExtensions
    {
        explicit Ext (MasterProcessor& p) : owner (p) {}
        void setIHostApplication (Steinberg::FUnknown* host) override { owner.reaper.attach (host); }
        MasterProcessor& owner;
    } ext { *this };
    tk::ReaperHost reaper;
    juce::String glueReqId;
    juce::File glueSidecar;
    double glueReqAt = 0, gluePolledAt = 0;
    float lastGlueV = 0;
    void timerCallback() override;
    void loadProfileIndex (int idx);
    void finishLearn();
    void finishRefine();
    void applyMatch();
    void setStatus (Status s, const juce::String& text);
    void pushEngineParams();
    tk::master::MatchSettings settingsFromParams() const;

    static juce::AudioProcessorValueTreeState::ParameterLayout layout();

    tk::master::MasterEngine engine;
    std::unique_ptr<tk::analysis::StreamingAnalyzer> inAn, outAn;
    std::atomic<bool> learnActive { false }, refineActive { false }, learnReset { false }, refineReset { false };
    std::atomic<bool> inBusy { false }, outBusy { false };
    std::atomic<bool> prepared { false };

    juce::Array<juce::File> profiles;
    tk::master::Profile profile;
    juce::String profileFileName;
    int loadedProfileIdx = -1;
    std::optional<tk::analysis::TrackStats> inStats;
    std::optional<double> lastOutLufs;
    tk::master::MatchResult match;
    double refineTrim = 0, anRate = 0;
    double lastEq = -1, lastWidth = -1, lastDyn = -1, paramChangeAt = 0;
    double lastGlueAmt = -1, glueMakeupDb = 0;
    bool lastGlueMatchValid = false;
    bool wasLearn = false, wasRefine = false;
    juce::String status = "Pick a profile, then Learn while the song plays.";
    juce::RangedAudioParameter *pProfile, *pLearn, *pApply, *pRefine, *pEq, *pWidth, *pCeil, *pTrim, *pAb, *pStatus, *pLevel, *pGlue,
                              *pDyn, *pGlueComp, *pSat, *pExcite, *pExciteHz;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (MasterProcessor)
};
