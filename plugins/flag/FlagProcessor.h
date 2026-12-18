#pragma once
// FLAG v1 (audio) plugin. Flags pitch and timing problems; never changes the audio.
//
// Threads:
//  - audio thread: downmix to mono, copy samples + host position (time, PPQ, tempo) into a lock-free FIFO.
//    Nothing else: no analysis, no allocation, no REAPER API.
//  - worker thread: runs tk::flag::Analyzer on the FIFO and hands finished notes/onsets over under a mutex.
//    No REAPER API.
//  - message (GUI) thread: a 10 Hz timer collects results, calls REAPER's native API (track/item GUIDs,
//    project path, edit cursor), loads the GLUE sidecar, builds the flag list, handles the host-settable
//    trigger parameters (Clear / Export / Jump). This is the ONLY thread that touches REAPER.

#include <juce_audio_processors/juce_audio_processors.h>
#include "FlagCore.h"
#include "FlagMidi.h"
#include "tk_reaper_host.h"

#include <atomic>
#include <memory>
#include <mutex>
#include <set>
#include <vector>

class FlagProcessor : public juce::AudioProcessor, private juce::Timer
{
public:
    FlagProcessor();
    ~FlagProcessor() override;

    void prepareToPlay (double sampleRate, int samplesPerBlock) override;
    void releaseResources() override {}
    bool isBusesLayoutSupported (const BusesLayout&) const override;
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override;
    using AudioProcessor::processBlock;

    juce::AudioProcessorEditor* createEditor() override;
    bool hasEditor() const override { return true; }
    const juce::String getName() const override { return "TK Flag"; }
    // MIDI passes through untouched, so FLAG can sit before an instrument.
    bool acceptsMidi() const override { return true; }
    bool producesMidi() const override { return true; }
    double getTailLengthSeconds() const override { return 0; }
    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return {}; }
    void changeProgramName (int, const juce::String&) override {}
    void getStateInformation (juce::MemoryBlock&) override;
    void setStateInformation (const void*, int) override;
    juce::VST3ClientExtensions* getVST3ClientExtensions() override { return &ext; }

    // ---- message thread API (editor)
    struct Row
    {
        bool glue = false;             // from the GLUE sidecar (else: this plugin's own playback analysis)
        juce::String id, type, unit;   // type: pitch / timing / out_of_key / clash
        double t0 = 0, t1 = 0, value = 0, confidence = 0;
        bool poly = false, low = false;
        juce::String detail, itemGuid, takeGuid, trackName;
        double gridPpq = -1, bpm = 0;
        int note = -1;
        juce::String source;           // audio_mono / audio_poly / midi (sidecar rows: as written by GLUE)
        juce::String fixKind, fixUnit; // suggested fix (exports)
        double fixAmount = 0;
        int midiIndex = -1;            // note index in the take (MIDI rows)
        double onsetS = -1;            // timing rows: the onset (project s)
    };
    juce::AudioProcessorValueTreeState apvts;
    const std::vector<Row>& rows() const { return rowList; }
    int rowsVersion() const { return rowsVer; }
    juce::String statusText() const;
    void jumpTo (int rowIndex);
    void clearLive();
    juce::File exportFlags();          // returns the written file (or a non-existent File on failure)
    void reloadSidecar() { sidecarCheckedAt = 0; sidecarMtime = {}; }
    juce::String sidecarInfo() const { return sidecarStatus; }
    // Step 9: manual nudge of one flag (GUI thread). Preview = dry run; apply requires the same preview first.
    void previewNudge (int rowIndex);
    bool applyNudge (int rowIndex);
    juce::String nudgeInfo() const { return nudgeText; }

private:
    struct Chunk { int n; double sr; tk::flag::HostPos pos; };
    struct LiveEvent
    {
        bool isNote = true;
        tk::flag::NoteEvent note;
        tk::flag::OnsetEvent onset;
        juce::String itemGuid, takeGuid;
        double time() const { return isNote ? note.t0 : onset.t; }
        int segment() const { return isNote ? note.segment : onset.segment; }
    };
    class Worker : public juce::Thread
    {
    public:
        explicit Worker (FlagProcessor& p) : juce::Thread ("TK Flag analysis"), owner (p) {}
        void run() override;
        FlagProcessor& owner;
    };

    void timerCallback() override;
    void pushChunk (const float* mono, int n, const tk::flag::HostPos& pos);
    bool drainFifo();  // worker thread
    void publish();    // worker thread
    void collectResults();
    void resolveReaper();
    void lookupItem (LiveEvent& e);
    juce::String projectFilePath() const;
    void checkSidecar();
    void scanMidi();
    struct NudgePlan
    {
        enum Kind { none, stretch, takePitch, envelope, midiMove, midiPitch } kind = none;
        bool ok = false;
        juce::String text, error, key;
        int row = -1, index = -1, deltaSemis = 0;
        double strength = 1, x = 0, len = 0, shift = 0, x0 = 0, x1 = 0, semis = 0, deltaPpq = 0;
        void* item = nullptr;
        void* take = nullptr;
    };
    bool resolveNudgeApi();
    NudgePlan planNudge (int rowIndex) const;
    void rebuildRows();
    tk::flag::FilterSettings filterSettings() const;
    void writeStatus();
    static juce::AudioProcessorValueTreeState::ParameterLayout layout();

    struct Ext final : juce::VST3ClientExtensions
    {
        explicit Ext (FlagProcessor& p) : owner (p) {}
        void setIHostApplication (Steinberg::FUnknown* host) override { owner.reaper.attach (host); }
        FlagProcessor& owner;
    } ext { *this };
    tk::ReaperHost reaper;

    // ---- audio -> worker FIFO (single producer, single consumer)
    static constexpr int kFifoSamples = 1 << 21, kFifoChunks = 1 << 14;
    juce::AbstractFifo sampleFifo { kFifoSamples }, chunkFifo { kFifoChunks };
    std::vector<float> sampleBuf;
    std::vector<Chunk> chunkBuf;
    std::vector<float> mono;
    std::atomic<bool> wasPlaying { false };
    std::atomic<int> droppedBlocks { 0 };
    double sr = 48000;

    // ---- worker
    Worker worker { *this };
    std::unique_ptr<tk::flag::Analyzer> analyzer;  // worker thread only
    std::vector<float> workerTmp;                   // worker thread only
    std::mutex outMutex;
    std::vector<tk::flag::NoteEvent> outNotes;
    std::vector<tk::flag::OnsetEvent> outOnsets;
    std::vector<tk::flag::Coverage> outCover;
    std::atomic<double> liveF0 { 0 }, livePoly { 0 };
    std::atomic<bool> workerBusy { false }, analyzerActive { false };
    double lastChunkAt = 0;  // worker thread

    // ---- message thread state
    juce::CriticalSection liveLock;  // liveEvents is also read by getStateInformation
    std::vector<LiveEvent> liveEvents;
    std::vector<Row> rowList;
    int rowsVer = 0;
    bool rowsDirty = true;
    std::vector<Row> sidecarRows;
    int sidecarOtherTracks = 0;
    juce::String sidecarStatus { "No sidecar loaded." };
    juce::Time sidecarMtime;
    juce::String sidecarPath;
    double sidecarCheckedAt = 0;
    juce::String trackGuid, trackName;
    double lastCoverageEnd = 0;
    bool analysing = false;
    juce::String lastExport;
    tk::flag::FilterSettings lastFilter;
    bool lastShowGlue = true;

    // REAPER API (resolved on the message thread)
    struct Api
    {
        bool ok = false;
        void* (*GetSetMediaTrackInfo) (void*, const char*, void*) = nullptr;
        bool (*GetTrackName) (void*, char*, int) = nullptr;
        void* (*GetTrackGUID) (void*) = nullptr;
        void (*guidToString) (const void*, char*) = nullptr;
        int (*CountTrackMediaItems) (void*) = nullptr;
        void* (*GetTrackMediaItem) (void*, int) = nullptr;
        double (*GetMediaItemInfo_Value) (void*, const char*) = nullptr;
        void* (*GetActiveTake) (void*) = nullptr;
        bool (*GetSetMediaItemInfo_String) (void*, const char*, char*, bool) = nullptr;
        bool (*GetSetMediaItemTakeInfo_String) (void*, const char*, char*, bool) = nullptr;
        void (*SetEditCurPos2) (void*, double, bool, bool) = nullptr;
        void* (*EnumProjects) (int, char*, int) = nullptr;
        // MIDI (Step 6)
        bool midiOk = false;
        bool (*TakeIsMIDI) (void*) = nullptr;
        int (*MIDI_CountEvts) (void*, int*, int*, int*) = nullptr;
        bool (*MIDI_GetNote) (void*, int, bool*, bool*, double*, double*, int*, int*, int*) = nullptr;
        double (*MIDI_GetProjTimeFromPPQPos) (void*, double) = nullptr;
        double (*MIDI_GetPPQPosFromProjQN) (void*, double) = nullptr;
        double (*TimeMap2_timeToQN) (void*, double) = nullptr;
        double (*TimeMap2_GetDividedBpmAtTime) (void*, double) = nullptr;
        int (*GetProjectStateChangeCount) (void*) = nullptr;
    } api;
    struct NudgeApi
    {
        bool ok = false;
        int (*SetTakeStretchMarker) (void*, int, double, const double*) = nullptr;
        int (*GetTakeNumStretchMarkers) (void*) = nullptr;
        double (*GetMediaItemTakeInfo_Value) (void*, const char*) = nullptr;
        bool (*SetMediaItemTakeInfo_Value) (void*, const char*, double) = nullptr;
        void* (*GetTakeEnvelopeByName) (void*, const char*) = nullptr;
        void (*Main_OnCommand) (int, int) = nullptr;
        void (*SelectAllMediaItems) (void*, bool) = nullptr;
        void (*SetMediaItemSelected) (void*, bool) = nullptr;
        bool (*IsMediaItemSelected) (void*) = nullptr;
        void (*SetActiveTake) (void*) = nullptr;
        int (*CountMediaItems) (void*) = nullptr;
        void* (*GetMediaItem) (void*, int) = nullptr;
        bool (*InsertEnvelopePoint) (void*, double, double, int, double, bool, bool*) = nullptr;
        bool (*Envelope_SortPoints) (void*) = nullptr;
        bool (*MIDI_SetNote) (void*, int, const bool*, const bool*, const double*, const double*, const int*, const int*, const int*, const bool*) = nullptr;
        bool (*MIDI_Sort) (void*) = nullptr;
        void (*Undo_BeginBlock2) (void*) = nullptr;
        void (*Undo_EndBlock2) (void*, const char*, int) = nullptr;
        void (*UpdateItemInProject) (void*) = nullptr;
    } nudgeApi;
    NudgePlan lastPreview;
    juce::String nudgeText;
    int nudgeCount = 0, glueDupHidden = 0, lastPreviewRow = -1;
    // Identifies this plugin instance in its saved state: REAPER hands an instance its own state back on undo/redo,
    // and then the flag list (analysis results, not project content) is kept rather than rolled back.
    const juce::String instanceId = juce::Uuid().toString();
    int undoRestoresKeptFlags = 0;
    std::set<juce::String> nudgedKeys;
    std::vector<tk::flag::midi::Note> midiNotes;
    tk::flag::midi::Key detectedKey, activeKey;
    int lastStateCount = -1, lastKeyIdx = -1;
    double midiScanAt = 0;
    void* track = nullptr;
    void* project = nullptr;

    juce::RangedAudioParameter *pNudge, *pPrevN, *pApplyN, *pKey, *pAnalyze, *pPitch, *pTiming, *pMinConf, *pGrid, *pA4, *pShowLow, *pShowGlue,
                               *pClear, *pExport, *pJump;
    float lastClearV = 0, lastExportV = 0;
    int lastPrevNV = 0, lastApplyNV = 0;
    int lastJumpV = 0, jumpPending = 0, exportCount = 0;
    bool exportPending = false, statusDirty = true;
    double lastJumpTime = -1;
    juce::String statusDir;  // TK_FLAG_STATUS_DIR (tests only)

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (FlagProcessor)
};
