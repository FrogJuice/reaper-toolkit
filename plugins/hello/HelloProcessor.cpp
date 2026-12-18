// TK Hello: hello-world VST3 + REAPER API feasibility probe (Step 0).
//
// Audio: pass-through. The probe runs ONLY on the message (GUI) thread, triggered either by
// the editor button or by the host setting the "Run probe" parameter (polled by a Timer on
// the message thread, so the audio thread never touches REAPER's API).

#include <juce_audio_utils/juce_audio_utils.h>
#include "tk_reaper_host.h"

#if JUCE_WINDOWS
 #include <windows.h>
#endif

struct ReaProject; struct MediaTrack; struct MediaItem; struct MediaItem_Take;

namespace
{
juce::File probeOutputFile()
{
    auto env = juce::SystemStats::getEnvironmentVariable ("TK_PROBE_OUT", {});
    if (env.isNotEmpty())
        return juce::File (env);
    return juce::File::getSpecialLocation (juce::File::tempDirectory).getChildFile ("tk_probe_result.json");
}
} // namespace

class HelloProcessor final : public juce::AudioProcessor,
                             private juce::Timer
{
public:
    HelloProcessor()
        : AudioProcessor (BusesProperties()
                              .withInput ("In", juce::AudioChannelSet::stereo(), true)
                              .withOutput ("Out", juce::AudioChannelSet::stereo(), true))
    {
        addParameter (runProbe = new juce::AudioParameterBool ({ "probe", 1 }, "Run probe", false));
        startTimerHz (20); // message thread
    }

    ~HelloProcessor() override { stopTimer(); }

    // ---- VST3 extension hook: where REAPER hands us IHostApplication -------------
    struct Ext final : juce::VST3ClientExtensions
    {
        explicit Ext (HelloProcessor& p) : owner (p) {}
        void setIHostApplication (Steinberg::FUnknown* host) override
        {
            owner.reaper.attach (host);
            owner.setIHostThreadWasMessageThread = tk::ReaperHost::onMessageThread();
        }
        HelloProcessor& owner;
    };
    juce::VST3ClientExtensions* getVST3ClientExtensions() override { return &ext; }

    // ---- Audio: untouched pass-through ------------------------------------------
    void prepareToPlay (double, int) override {}
    void releaseResources() override {}
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override {}
    bool isBusesLayoutSupported (const BusesLayout& l) const override
    {
        return l.getMainOutputChannelSet() == l.getMainInputChannelSet();
    }

    // ---- Boilerplate --------------------------------------------------------------
    const juce::String getName() const override { return "TK Hello"; }
    bool acceptsMidi() const override { return false; }
    bool producesMidi() const override { return false; }
    double getTailLengthSeconds() const override { return 0; }
    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return {}; }
    void changeProgramName (int, const juce::String&) override {}
    void getStateInformation (juce::MemoryBlock&) override {}
    void setStateInformation (const void*, int) override {}
    bool hasEditor() const override { return true; }
    juce::AudioProcessorEditor* createEditor() override;

    // ---- Probe (message thread only) --------------------------------------------
    juce::String runFeasibilityProbe();
    juce::String lastReport { "Probe not run yet." };
    tk::ReaperHost reaper;
    bool setIHostThreadWasMessageThread = false;

private:
    void timerCallback() override
    {
        if (runProbe->get())
        {
            runFeasibilityProbe();
            *runProbe = false; // re-arm
        }
    }

    Ext ext { *this };
    juce::AudioParameterBool* runProbe = nullptr;
};

juce::String HelloProcessor::runFeasibilityProbe()
{
    juce::DynamicObject::Ptr r = new juce::DynamicObject();
    const bool onMsg = tk::ReaperHost::onMessageThread();
    r->setProperty ("probe_on_message_thread", onMsg);
    r->setProperty ("set_ihost_on_message_thread", setIHostThreadWasMessageThread);
    r->setProperty ("ireaper_host_application", reaper.isReaper());

    auto finish = [&] (const juce::String& status)
    {
        r->setProperty ("status", status);
        auto json = juce::JSON::toString (juce::var (r.get()), false);
        probeOutputFile().replaceWithText (json);
        lastReport = json;
        return json;
    };

    if (! onMsg)
        return finish ("refused: not on message thread");
    if (! reaper.isReaper())
        return finish ("no IReaperHostApplication (not REAPER?)");

    // Resolve functions
    auto GetAppVersion            = reaper.get<const char* (*)()> ("GetAppVersion");
    auto GetMainHwnd              = reaper.get<HWND (*)()> ("GetMainHwnd");
    auto GetSelectedMediaItem     = reaper.get<MediaItem* (*) (ReaProject*, int)> ("GetSelectedMediaItem");
    auto CountTrackMediaItems     = reaper.get<int (*) (MediaTrack*)> ("CountTrackMediaItems");
    auto GetTrackMediaItem        = reaper.get<MediaItem* (*) (MediaTrack*, int)> ("GetTrackMediaItem");
    auto GetActiveTake            = reaper.get<MediaItem_Take* (*) (MediaItem*)> ("GetActiveTake");
    auto Undo_BeginBlock2         = reaper.get<void (*) (ReaProject*)> ("Undo_BeginBlock2");
    auto Undo_EndBlock2           = reaper.get<void (*) (ReaProject*, const char*, int)> ("Undo_EndBlock2");
    auto SetTakeStretchMarker     = reaper.get<int (*) (MediaItem_Take*, int, double, const double*)> ("SetTakeStretchMarker");
    auto GetTakeNumStretchMarkers = reaper.get<int (*) (MediaItem_Take*)> ("GetTakeNumStretchMarkers");
    auto GetTakeStretchMarker     = reaper.get<int (*) (MediaItem_Take*, int, double*, double*)> ("GetTakeStretchMarker");
    auto GetTakeVal               = reaper.get<double (*) (MediaItem_Take*, const char*)> ("GetMediaItemTakeInfo_Value");
    auto SetTakeVal               = reaper.get<bool (*) (MediaItem_Take*, const char*, double)> ("SetMediaItemTakeInfo_Value");
    auto UpdateArrange            = reaper.get<void (*)()> ("UpdateArrange");

    const bool allResolved = GetAppVersion && GetMainHwnd && GetSelectedMediaItem && CountTrackMediaItems
                          && GetTrackMediaItem && GetActiveTake && Undo_BeginBlock2 && Undo_EndBlock2
                          && SetTakeStretchMarker && GetTakeNumStretchMarkers && GetTakeStretchMarker
                          && GetTakeVal && SetTakeVal && UpdateArrange;
    r->setProperty ("all_functions_resolved", allResolved);
    if (! allResolved)
        return finish ("missing API functions");

    r->setProperty ("reaper_version", juce::String (GetAppVersion()));

   #if JUCE_WINDOWS
    DWORD mainThread = GetWindowThreadProcessId (GetMainHwnd(), nullptr);
    r->setProperty ("same_thread_as_reaper_main_window", mainThread == GetCurrentThreadId());
   #endif

    auto* proj  = static_cast<ReaProject*> (reaper.getParent (3));
    auto* track = static_cast<MediaTrack*> (reaper.getParent (1));
    r->setProperty ("parent_project_found", proj != nullptr);
    r->setProperty ("parent_track_found", track != nullptr);

    MediaItem* item = GetSelectedMediaItem (proj, 0);
    if (item == nullptr && track != nullptr && CountTrackMediaItems (track) > 0)
        item = GetTrackMediaItem (track, 0);
    MediaItem_Take* take = item ? GetActiveTake (item) : nullptr;
    if (take == nullptr)
        return finish ("no item/take to edit (select an item or put one on this track)");

    const int markersBefore = GetTakeNumStretchMarkers (take);
    const double pitchBefore = GetTakeVal (take, "D_PITCH");

    // One undo block around both native, non-destructive edits.
    Undo_BeginBlock2 (proj);
    const double src = 1.05;                       // source pos 1.05 s placed at 1.00 s -> stretch
    const int i0 = SetTakeStretchMarker (take, -1, 0.50, nullptr);
    const int i1 = SetTakeStretchMarker (take, -1, 1.00, &src);
    SetTakeVal (take, "D_PITCH", pitchBefore + 0.37); // +37 cents take pitch
    Undo_EndBlock2 (proj, "TK Hello probe: stretch markers + take pitch", -1);
    UpdateArrange();

    const int markersAfter = GetTakeNumStretchMarkers (take);
    const double pitchAfter = GetTakeVal (take, "D_PITCH");
    double m1pos = 0, m1src = 0;
    if (i1 >= 0) GetTakeStretchMarker (take, i1, &m1pos, &m1src);

    r->setProperty ("stretch_markers_before", markersBefore);
    r->setProperty ("stretch_markers_after", markersAfter);
    r->setProperty ("marker_indices", juce::String (i0) + "," + juce::String (i1));
    r->setProperty ("marker1_pos", m1pos);
    r->setProperty ("marker1_srcpos", m1src);
    r->setProperty ("pitch_before", pitchBefore);
    r->setProperty ("pitch_after", pitchAfter);

    const bool ok = markersAfter == markersBefore + 2 && std::abs (pitchAfter - pitchBefore - 0.37) < 1e-9
                 && std::abs (m1src - 1.05) < 1e-9;
    return finish (ok ? "ok" : "edits did not read back as expected");
}

// ---- Editor ---------------------------------------------------------------------
class HelloEditor final : public juce::AudioProcessorEditor
{
public:
    explicit HelloEditor (HelloProcessor& p) : AudioProcessorEditor (p), proc (p)
    {
        title.setText ("Hello from TK Hello", juce::dontSendNotification);
        title.setFont (juce::FontOptions (20.0f, juce::Font::bold));
        addAndMakeVisible (title);

        probeButton.onClick = [this] { report.setText (proc.runFeasibilityProbe(), false); };
        addAndMakeVisible (probeButton);

        report.setMultiLine (true);
        report.setReadOnly (true);
        report.setText (proc.reaper.isReaper() ? "Running in REAPER. " + proc.lastReport
                                               : "IReaperHostApplication not available.", false);
        addAndMakeVisible (report);
        setSize (520, 300);
    }

    void paint (juce::Graphics& g) override { g.fillAll (juce::Colour (0xff20242a)); }
    void resized() override
    {
        auto b = getLocalBounds().reduced (10);
        title.setBounds (b.removeFromTop (30));
        probeButton.setBounds (b.removeFromTop (30).removeFromLeft (260));
        b.removeFromTop (8);
        report.setBounds (b);
    }

private:
    HelloProcessor& proc;
    juce::Label title;
    juce::TextButton probeButton { "Run REAPER API probe (edits selected item)" };
    juce::TextEditor report;
};

juce::AudioProcessorEditor* HelloProcessor::createEditor() { return new HelloEditor (*this); }

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new HelloProcessor(); }
