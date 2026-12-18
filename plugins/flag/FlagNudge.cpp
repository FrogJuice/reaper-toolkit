// FLAG Step 9: manual "nudge to grid / to pitch" for one flag, using REAPER's native API on the GUI thread.
// Same edits as GLUE's auto-fix (glue/bridge/tk_bridge_fix.lua): stretch marker (timing), take pitch envelope or take
// pitch (pitch), MIDI note move / transpose (MIDI). Rules: only the flagged item on THIS track, non-destructive,
// one undo point, and a preview (dry run) of exactly the same change is required before applying.
#include "FlagProcessor.h"

#include <cmath>

using tk::flag::noteName;
namespace
{
juce::String fmtS (double s) { return juce::String (s, 3) + " s"; }
} // namespace

bool FlagProcessor::resolveNudgeApi()
{
    if (nudgeApi.ok) return true;
    if (! api.midiOk) return false;
    auto& n = nudgeApi;
    n.SetTakeStretchMarker = reaper.get<decltype (n.SetTakeStretchMarker)> ("SetTakeStretchMarker");
    n.GetTakeNumStretchMarkers = reaper.get<decltype (n.GetTakeNumStretchMarkers)> ("GetTakeNumStretchMarkers");
    n.GetMediaItemTakeInfo_Value = reaper.get<decltype (n.GetMediaItemTakeInfo_Value)> ("GetMediaItemTakeInfo_Value");
    n.SetMediaItemTakeInfo_Value = reaper.get<decltype (n.SetMediaItemTakeInfo_Value)> ("SetMediaItemTakeInfo_Value");
    n.GetTakeEnvelopeByName = reaper.get<decltype (n.GetTakeEnvelopeByName)> ("GetTakeEnvelopeByName");
    n.Main_OnCommand = reaper.get<decltype (n.Main_OnCommand)> ("Main_OnCommand");
    n.SelectAllMediaItems = reaper.get<decltype (n.SelectAllMediaItems)> ("SelectAllMediaItems");
    n.SetMediaItemSelected = reaper.get<decltype (n.SetMediaItemSelected)> ("SetMediaItemSelected");
    n.IsMediaItemSelected = reaper.get<decltype (n.IsMediaItemSelected)> ("IsMediaItemSelected");
    n.SetActiveTake = reaper.get<decltype (n.SetActiveTake)> ("SetActiveTake");
    n.CountMediaItems = reaper.get<decltype (n.CountMediaItems)> ("CountMediaItems");
    n.GetMediaItem = reaper.get<decltype (n.GetMediaItem)> ("GetMediaItem");
    n.InsertEnvelopePoint = reaper.get<decltype (n.InsertEnvelopePoint)> ("InsertEnvelopePoint");
    n.Envelope_SortPoints = reaper.get<decltype (n.Envelope_SortPoints)> ("Envelope_SortPoints");
    n.MIDI_SetNote = reaper.get<decltype (n.MIDI_SetNote)> ("MIDI_SetNote");
    n.MIDI_Sort = reaper.get<decltype (n.MIDI_Sort)> ("MIDI_Sort");
    n.Undo_BeginBlock2 = reaper.get<decltype (n.Undo_BeginBlock2)> ("Undo_BeginBlock2");
    n.Undo_EndBlock2 = reaper.get<decltype (n.Undo_EndBlock2)> ("Undo_EndBlock2");
    n.UpdateItemInProject = reaper.get<decltype (n.UpdateItemInProject)> ("UpdateItemInProject");
    n.ok = n.SetTakeStretchMarker && n.GetTakeNumStretchMarkers && n.GetMediaItemTakeInfo_Value && n.SetMediaItemTakeInfo_Value
        && n.GetTakeEnvelopeByName && n.Main_OnCommand && n.SelectAllMediaItems && n.SetMediaItemSelected && n.IsMediaItemSelected
        && n.SetActiveTake && n.CountMediaItems && n.GetMediaItem && n.InsertEnvelopePoint && n.Envelope_SortPoints
        && n.MIDI_SetNote && n.MIDI_Sort && n.Undo_BeginBlock2 && n.Undo_EndBlock2 && n.UpdateItemInProject;
    return n.ok;
}

FlagProcessor::NudgePlan FlagProcessor::planNudge (int rowIndex) const
{
    NudgePlan p;
    p.row = rowIndex;
    p.strength = pNudge->convertFrom0to1 (pNudge->getValue()) / 100.0;
    if (rowIndex < 0 || rowIndex >= (int) rowList.size()) { p.error = "no such flag"; return p; }
    const auto& r = rowList[(size_t) rowIndex];
    p.key = r.id + "@" + juce::String (r.t0, 6) + "/" + r.type;
    if (! api.ok || ! nudgeApi.ok || track == nullptr) { p.error = "REAPER API not available"; return p; }
    if (r.fixKind.isEmpty() || r.fixKind == "none") { p.error = "no automatic fix for this flag (" + r.type + (r.poly ? ", polyphonic" : "") + ")"; return p; }
    if (r.itemGuid.isEmpty()) { p.error = "flag has no item"; return p; }
    if (p.strength <= 0) { p.error = "nudge strength is 0"; return p; }

    // the item must be on THIS track
    const int nItems = api.CountTrackMediaItems (track);
    for (int i = 0; i < nItems && p.item == nullptr; ++i)
    {
        void* it = api.GetTrackMediaItem (track, i);
        char g[128] = {};
        api.GetSetMediaItemInfo_String (it, "GUID", g, false);
        if (juce::String (g).equalsIgnoreCase (r.itemGuid)) p.item = it;
    }
    if (p.item == nullptr) { p.error = "item not on this track (moved or deleted?)"; return p; }
    p.take = api.GetActiveTake (p.item);
    if (p.take == nullptr) { p.error = "item has no take"; return p; }
    if (r.takeGuid.isNotEmpty())
    {
        char g[128] = {};
        api.GetSetMediaItemTakeInfo_String (p.take, "GUID", g, false);
        if (! juce::String (g).equalsIgnoreCase (r.takeGuid)) { p.error = "active take changed since the flag was found"; return p; }
    }
    const double pos = api.GetMediaItemInfo_Value (p.item, "D_POSITION");
    p.len = api.GetMediaItemInfo_Value (p.item, "D_LENGTH");
    const bool isMidi = api.TakeIsMIDI (p.take);
    const auto& k = r.fixKind;

    if (k == "midi_note_move" || k == "midi_note_pitch")
    {
        if (! isMidi) { p.error = "not a MIDI take"; return p; }
        bool sel = false, mu = false; double sp = 0, ep = 0; int ch = 0, pi = 0, ve = 0;
        if (r.midiIndex < 0 || ! api.MIDI_GetNote (p.take, r.midiIndex, &sel, &mu, &sp, &ep, &ch, &pi, &ve)) { p.error = "note not found"; return p; }
        if (std::abs (api.MIDI_GetProjTimeFromPPQPos (p.take, sp) - r.t0) > 0.002 || (r.note >= 0 && ! r.glue && pi != r.note))
        { p.error = "the note changed since the flag was found"; return p; }
        p.index = r.midiIndex;
        if (k == "midi_note_move")
        {
            p.kind = NudgePlan::midiMove;
            p.deltaPpq = std::round (r.fixAmount * p.strength);
            p.text = "Move MIDI note " + juce::String (noteName (pi)) + " at " + fmtS (r.t0) + " by " + juce::String ((int) p.deltaPpq) + " ticks ("
                   + juce::String (-r.value * p.strength, 1) + " ms)";
        }
        else
        {
            if (p.strength < 0.5) { p.error = "out-of-key notes move by whole semitones: strength must be >= 50%"; return p; }
            p.kind = NudgePlan::midiPitch;
            p.deltaSemis = (int) std::lround (r.fixAmount);
            p.text = "Transpose MIDI note " + juce::String (noteName (pi)) + " at " + fmtS (r.t0) + " to " + juce::String (noteName (pi + p.deltaSemis));
        }
        p.ok = true;
        return p;
    }
    if (isMidi) { p.error = "MIDI take: audio fix not applicable"; return p; }
    if (k == "stretch_marker")
    {
        if (nudgeApi.GetTakeNumStretchMarkers (p.take) > 0) { p.error = "take already has stretch markers (not handled in v1)"; return p; }
        const double onset = r.onsetS >= 0 ? r.onsetS : (r.value > 0 ? r.t1 : r.t0);
        p.x = onset - pos;
        if (p.x <= 0.01 || p.x >= p.len - 0.01) { p.error = "onset outside the item"; return p; }
        p.kind = NudgePlan::stretch;
        p.shift = r.fixAmount * p.strength;
        p.text = "Stretch marker at " + fmtS (onset) + ": move the onset " + juce::String (p.shift * 1000, 1) + " ms (anchors +/-"
               + juce::String (std::min (0.12, std::min (p.x - 0.005, p.len - p.x - 0.005)) * 1000, 0) + " ms)";
        p.ok = true;
        return p;
    }
    if (k == "take_pitch" || k == "pitch_envelope")
    {
        p.x0 = std::max (0.0, r.t0 - pos);
        p.x1 = std::min (p.len, r.t1 - pos);
        if (p.x1 <= p.x0) { p.error = "note outside the item"; return p; }
        p.semis = r.fixAmount * p.strength;
        const bool fills = p.x0 < 0.05 && p.len - p.x1 < 0.05;
        p.kind = fills ? NudgePlan::takePitch : NudgePlan::envelope;
        p.text = fills ? "Take pitch " + juce::String (p.semis, 3) + " st (the note fills the item)"
                       : "Pitch envelope " + fmtS (r.t0) + " to " + fmtS (r.t1) + ": " + juce::String (p.semis, 3) + " st";
        p.ok = true;
        return p;
    }
    p.error = "unknown fix " + k;
    return p;
}

void FlagProcessor::previewNudge (int rowIndex)
{
    jassert (tk::ReaperHost::onMessageThread());
    resolveNudgeApi();
    lastPreview = planNudge (rowIndex);
    lastPreviewRow = rowIndex;
    nudgeText = lastPreview.ok ? "Preview (nothing changed yet): " + lastPreview.text : "Can't nudge: " + lastPreview.error;
    statusDirty = true;
}

bool FlagProcessor::applyNudge (int rowIndex)
{
    jassert (tk::ReaperHost::onMessageThread());
    resolveNudgeApi();
    const auto p = planNudge (rowIndex);
    if (! p.ok) { nudgeText = "Can't nudge: " + p.error; statusDirty = true; return false; }
    if (! lastPreview.ok || lastPreview.key != p.key || lastPreview.text != p.text)
    {
        nudgeText = "Preview this nudge first (the change must be listed before it is applied).";
        statusDirty = true;
        return false;
    }
    auto& n = nudgeApi;
    const auto& r = rowList[(size_t) rowIndex];
    n.Undo_BeginBlock2 (project);
    bool ok = true;
    juce::String err;
    switch (p.kind)
    {
        case NudgePlan::stretch:
        {
            const double O = n.GetMediaItemTakeInfo_Value (p.take, "D_STARTOFFS"), R = n.GetMediaItemTakeInfo_Value (p.take, "D_PLAYRATE");
            const double w = std::min (0.12, std::min (p.x - 0.005, p.len - p.x - 0.005));
            const double a0 = p.x - w, a1 = p.x + w, s0 = O + a0 * R, s1 = O + a1 * R, sx = O + p.x * R;
            n.SetTakeStretchMarker (p.take, -1, a0, &s0);
            n.SetTakeStretchMarker (p.take, -1, a1, &s1);
            n.SetTakeStretchMarker (p.take, -1, p.x + p.shift, &sx);
            break;
        }
        case NudgePlan::takePitch:
            n.SetMediaItemTakeInfo_Value (p.take, "D_PITCH", n.GetMediaItemTakeInfo_Value (p.take, "D_PITCH") + p.semis);
            break;
        case NudgePlan::envelope:
        {
            void* env = n.GetTakeEnvelopeByName (p.take, "Pitch");
            if (env == nullptr)
            {
                // create it with REAPER's own action on this item only; restore the item selection afterwards
                std::vector<std::pair<void*, bool>> sel;
                for (int i = 0; i < n.CountMediaItems (project); ++i) { void* it = n.GetMediaItem (project, i); sel.push_back ({ it, n.IsMediaItemSelected (it) }); }
                n.SelectAllMediaItems (project, false);
                n.SetMediaItemSelected (p.item, true);
                n.SetActiveTake (p.take);
                n.Main_OnCommand (41612, 0);  // Take: Toggle take pitch envelope
                for (auto& [it, s] : sel) n.SetMediaItemSelected (it, s);
                env = n.GetTakeEnvelopeByName (p.take, "Pitch");
            }
            if (env == nullptr) { ok = false; err = "could not create the take pitch envelope"; break; }
            bool noSort = true;
            const double ramp = 0.004;
            n.InsertEnvelopePoint (env, std::max (0.0, p.x0 - ramp), 0, 0, 0, false, &noSort);
            n.InsertEnvelopePoint (env, p.x0, p.semis, 0, 0, false, &noSort);
            n.InsertEnvelopePoint (env, p.x1, p.semis, 0, 0, false, &noSort);
            n.InsertEnvelopePoint (env, std::min (p.len, p.x1 + ramp), 0, 0, 0, false, &noSort);
            n.Envelope_SortPoints (env);
            break;
        }
        case NudgePlan::midiMove:
        case NudgePlan::midiPitch:
        {
            bool sel = false, mu = false; double sp = 0, ep = 0; int ch = 0, pi = 0, ve = 0;
            api.MIDI_GetNote (p.take, p.index, &sel, &mu, &sp, &ep, &ch, &pi, &ve);
            bool noSort = false;
            if (p.kind == NudgePlan::midiMove)
            {
                double s2 = sp + p.deltaPpq, e2 = ep + p.deltaPpq;
                n.MIDI_SetNote (p.take, p.index, nullptr, nullptr, &s2, &e2, nullptr, nullptr, nullptr, &noSort);
            }
            else
            {
                int p2 = pi + p.deltaSemis;
                n.MIDI_SetNote (p.take, p.index, nullptr, nullptr, nullptr, nullptr, nullptr, &p2, nullptr, &noSort);
            }
            n.MIDI_Sort (p.take);
            break;
        }
        default: ok = false; err = "nothing to do";
    }
    n.UpdateItemInProject (p.item);
    const auto undoName = "TK Flag: nudge " + r.type + " on " + (trackName.isNotEmpty() ? trackName : juce::String ("track"));
    n.Undo_EndBlock2 (project, undoName.toRawUTF8(), -1);
    lastPreview = {};
    if (ok)
    {
        ++nudgeCount;
        nudgedKeys.insert (p.key);
        nudgeText = "Done (" + undoName + ", one undo step): " + p.text;
        lastStateCount = -1;  // MIDI: re-read the notes now
        rowsDirty = true;
    }
    else nudgeText = "Nudge failed: " + err;
    statusDirty = true;
    return ok;
}
