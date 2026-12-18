#include "FlagEditor.h"
#include "FlagCore.h"

namespace
{
enum Col { cNum = 1, cTime, cBeat, cType, cDev, cConf, cSrc, cDetail };
const juce::Colour kBg (0xff1d2026), kPanel (0xff262a32), kText (0xffe6e8eb), kDim (0xff8a919c),
                   kPitch (0xffe0a040), kTiming (0xff4aa8e0), kGlue (0xff9a7ce0), kSel (0xff3a4250);

juce::String fmtTime (double t)
{
    const int m = (int) (t / 60);
    return juce::String (m) + ":" + juce::String (t - m * 60.0, 3).paddedLeft ('0', 6);
}

void setupSlider (juce::Slider& s, const juce::String& suffix)
{
    s.setSliderStyle (juce::Slider::LinearHorizontal);
    s.setTextBoxStyle (juce::Slider::TextBoxRight, false, 64, 20);
    s.setTextValueSuffix (suffix);
}
} // namespace

FlagEditor::FlagEditor (FlagProcessor& p) : AudioProcessorEditor (p), proc (p)
{
    setupSlider (pitch, " c");
    setupSlider (timing, " ms");
    setupSlider (minConf, "");
    setupSlider (a4, " Hz");
    for (auto* c : std::initializer_list<juce::Component*> { &analyze, &showLow, &showGlue, &pitch, &timing, &minConf, &a4, &grid,
                                                             &pitchL, &timingL, &minConfL, &a4L, &gridL, &key, &keyL, &clearB, &exportB, &reloadB,
                                                             &status, &sidecar, &table, &previewB, &applyB, &nudge, &nudgeL, &nudgeInfo })
        addAndMakeVisible (c);
    grid.addItemList ({ "1/4", "1/8", "1/16", "1/32", "1/8T", "1/16T" }, 1);
    aAnalyze = std::make_unique<BA> (proc.apvts, "analyze", analyze);
    aShowLow = std::make_unique<BA> (proc.apvts, "showlow", showLow);
    aShowGlue = std::make_unique<BA> (proc.apvts, "showglue", showGlue);
    aPitch = std::make_unique<SA> (proc.apvts, "pitch", pitch);
    aTiming = std::make_unique<SA> (proc.apvts, "timing", timing);
    aMinConf = std::make_unique<SA> (proc.apvts, "minconf", minConf);
    aA4 = std::make_unique<SA> (proc.apvts, "a4", a4);
    aGrid = std::make_unique<CA> (proc.apvts, "grid", grid);
    if (auto* kp = dynamic_cast<juce::AudioParameterChoice*> (proc.apvts.getParameter ("key")))
        key.addItemList (kp->choices, 1);
    aKey = std::make_unique<CA> (proc.apvts, "key", key);
    key.setTooltip ("Key for MIDI out-of-key flags: detected from the notes, set by hand, or off");

    pitch.setTooltip ("Flag notes further than this from the nearest semitone");
    timing.setTooltip ("Flag onsets further than this from the nearest grid line");
    minConf.setTooltip ("Hide flags below this confidence (unless 'Show low confidence' is on)");
    clearB.setTooltip ("Forget this plugin's own playback flags (GLUE flags stay)");
    exportB.setTooltip ("Write this track's playback flags as tk.analysis JSON next to the project");
    reloadB.setTooltip ("Re-read <project>.tk-analysis.json written by GLUE");
    clearB.onClick = [this] { proc.clearLive(); };
    setupSlider (nudge, " %");
    aNudge = std::make_unique<SA> (proc.apvts, "nudge", nudge);
    nudgeL.setColour (juce::Label::textColourId, kDim);
    nudgeInfo.setColour (juce::Label::textColourId, kText);
    previewB.setTooltip ("Show exactly what a nudge of the selected flag would change (nothing is changed)");
    applyB.setTooltip ("Apply the previewed nudge: native, non-destructive, one undo step, only this flag's item");
    previewB.onClick = [this] { proc.previewNudge (modelRow (table.getSelectedRow())); };
    applyB.onClick = [this] { proc.applyNudge (modelRow (table.getSelectedRow())); };
    exportB.onClick = [this] { proc.exportFlags(); };
    reloadB.onClick = [this] { proc.reloadSidecar(); };

    status.setColour (juce::Label::textColourId, kText);
    sidecar.setColour (juce::Label::textColourId, kDim);
    for (auto* l : { &pitchL, &timingL, &minConfL, &a4L, &gridL, &keyL }) l->setColour (juce::Label::textColourId, kDim);

    auto& h = table.getHeader();
    h.addColumn ("#", cNum, 44);
    h.addColumn ("Time", cTime, 76);
    h.addColumn ("Beat", cBeat, 60);
    h.addColumn ("Type", cType, 60);
    h.addColumn ("Deviation", cDev, 80);
    h.addColumn ("Conf.", cConf, 50);
    h.addColumn ("Source", cSrc, 64);
    h.addColumn ("Detail", cDetail, 340);
    table.setModel (this);
    table.setColour (juce::ListBox::backgroundColourId, kPanel);
    table.setRowHeight (20);
    table.getHeader().setStretchToFitActive (true);

    setResizable (true, true);
    setResizeLimits (640, 320, 1600, 1200);
    setSize (900, 520);
    startTimerHz (5);
}

FlagEditor::~FlagEditor() { stopTimer(); table.setModel (nullptr); }

void FlagEditor::paint (juce::Graphics& g)
{
    g.fillAll (kBg);
    g.setColour (kText);
    g.setFont (juce::FontOptions (16.0f, juce::Font::bold));
    g.drawText ("TK Flag", 10, 6, 120, 22, juce::Justification::centredLeft);
    g.setColour (kDim);
    g.setFont (juce::FontOptions (12.0f));
    g.drawText ("pitch & timing flags (audio unchanged)", 84, 6, 300, 22, juce::Justification::centredLeft);
}

void FlagEditor::resized()
{
    auto r = getLocalBounds().reduced (8);
    auto top = r.removeFromTop (24);
    top.removeFromLeft (330);
    analyze.setBounds (top.removeFromRight (190));

    r.removeFromTop (4);
    auto row1 = r.removeFromTop (24);
    auto place = [] (juce::Rectangle<int>& row, juce::Label& l, juce::Component& c, int lw, int cw)
    {
        l.setBounds (row.removeFromLeft (lw));
        c.setBounds (row.removeFromLeft (cw));
        row.removeFromLeft (8);
    };
    const int w = row1.getWidth();
    place (row1, pitchL, pitch, 40, (w - 200) / 3);
    place (row1, timingL, timing, 46, (w - 200) / 3);
    place (row1, minConfL, minConf, 62, (w - 200) / 3 - 20);

    r.removeFromTop (4);
    auto row2 = r.removeFromTop (24);
    place (row2, gridL, grid, 34, 76);
    place (row2, a4L, a4, 26, 120);
    place (row2, keyL, key, 28, 110);
    reloadB.setBounds (row2.removeFromRight (104));
    row2.removeFromRight (6);
    exportB.setBounds (row2.removeFromRight (62));
    row2.removeFromRight (6);
    clearB.setBounds (row2.removeFromRight (54));
    row2.removeFromRight (6);
    showGlue.setBounds (row2.removeFromRight (128));
    showLow.setBounds (row2.removeFromRight (juce::jmin (150, row2.getWidth())));
    showLow.setButtonText (row2.getWidth() < 150 ? "Low conf." : "Show low confidence");

    r.removeFromTop (4);
    auto row3 = r.removeFromTop (24);
    place (row3, nudgeL, nudge, 46, 170);
    previewB.setBounds (row3.removeFromLeft (110));
    row3.removeFromLeft (6);
    applyB.setBounds (row3.removeFromLeft (100));
    row3.removeFromLeft (8);
    nudgeInfo.setBounds (row3);
    r.removeFromTop (4);
    status.setBounds (r.removeFromTop (20));
    sidecar.setBounds (r.removeFromTop (18));
    r.removeFromTop (4);
    table.setBounds (r);
}

int FlagEditor::getNumRows() { return (int) order.size(); }

int FlagEditor::modelRow (int displayRow) const
{
    if (displayRow < 0 || displayRow >= (int) order.size()) return -1;
    const int m = order[(size_t) displayRow];
    return m < (int) proc.rows().size() ? m : -1;
}

void FlagEditor::rebuildOrder()
{
    const auto& rows = proc.rows();
    const int keepSel = modelRow (table.getSelectedRow());
    order.resize (rows.size());
    for (size_t i = 0; i < order.size(); ++i) order[i] = (int) i;
    if (sortCol != 0)
    {
        auto src = [] (const FlagProcessor::Row& r)
        { return r.glue ? "GLUE " + r.id : r.source == "midi" ? juce::String ("midi") : juce::String (r.poly ? "poly" : "live"); };
        auto cmp = [&] (int a, int b)
        {
            const auto& x = rows[(size_t) a];
            const auto& y = rows[(size_t) b];
            int c = 0;
            auto num = [] (double u, double v) { return u < v ? -1 : (u > v ? 1 : 0); };
            switch (sortCol)
            {
                case cNum: c = num (a, b); break;
                case cTime: c = num (x.t0, y.t0); break;
                case cBeat: c = num (x.gridPpq, y.gridPpq); break;
                case cType: c = x.type.compareIgnoreCase (y.type); break;
                case cDev: c = num (std::abs (x.value), std::abs (y.value)); break;   // size of the deviation
                case cConf: c = num (x.confidence, y.confidence); break;
                case cSrc: c = src (x).compareIgnoreCase (src (y)); break;
                case cDetail: c = x.detail.compareIgnoreCase (y.detail); break;
                default: break;
            }
            if (! sortFwd) c = -c;
            if (c == 0) c = num (x.t0, y.t0);          // ties: by time
            return c < 0;
        };
        std::stable_sort (order.begin(), order.end(), cmp);
    }
    table.updateContent();
    if (keepSel >= 0)
        for (size_t i = 0; i < order.size(); ++i)
            if (order[i] == keepSel) { table.selectRow ((int) i, false, true); break; }
    table.repaint();
}

void FlagEditor::sortOrderChanged (int columnId, bool forwards)
{
    sortCol = columnId; sortFwd = forwards;
    rebuildOrder();
}

void FlagEditor::paintRowBackground (juce::Graphics& g, int row, int, int, bool selected)
{
    const int m = modelRow (row);
    if (m < 0) return;
    const auto& r = proc.rows()[(size_t) m];
    g.fillAll (selected ? kSel : (row % 2 ? kPanel : kPanel.brighter (0.04f)));
    if (r.glue) { g.setColour (kGlue.withAlpha (0.12f)); g.fillAll(); }
}

juce::String FlagEditor::cellText (int row, int col) const
{
    const int m = modelRow (row);
    if (m < 0) return {};
    const auto& r = proc.rows()[(size_t) m];
    switch (col)
    {
        case cNum: return juce::String (m + 1);      // the flag's own number (stays with it when sorting)
        case cTime: return fmtTime (r.t0);
        case cBeat: return r.gridPpq >= 0 ? juce::String (r.gridPpq + 1, 2) : juce::String ("-");
        case cType: return r.type;
        case cDev: return (r.value >= 0 ? "+" : "") + juce::String (r.value, r.unit == "semitones" ? 0 : 1)
                          + (r.unit == "cents" ? " c" : r.unit == "ms" ? " ms" : r.unit == "semitones" ? " st" : " " + r.unit);
        case cConf: return juce::String (r.confidence, 2) + (r.low ? "*" : "");
        case cSrc: return r.glue ? "GLUE " + r.id : r.source == "midi" ? juce::String ("midi") : (r.poly ? "poly" : "live");
        case cDetail: return r.detail;
        default: return {};
    }
}

void FlagEditor::paintCell (juce::Graphics& g, int row, int col, int w, int h, bool)
{
    const int m = modelRow (row);
    if (m < 0) return;
    const auto& r = proc.rows()[(size_t) m];
    auto c = kText;
    if (col == cType) c = r.type == "pitch" ? kPitch : r.type == "timing" ? kTiming : kGlue;
    if (col == cSrc && r.glue) c = kGlue;
    if (r.low || r.poly) c = c.withAlpha (0.55f);
    g.setColour (c);
    g.setFont (juce::FontOptions (13.0f));
    g.drawText (cellText (row, col), 4, 0, w - 6, h, col == cDetail ? juce::Justification::centredLeft : juce::Justification::centredLeft, true);
}

juce::String FlagEditor::getCellTooltip (int row, int col)
{
    juce::ignoreUnused (col);
    const int m = modelRow (row);
    if (m < 0) return {};
    const auto& r = proc.rows()[(size_t) m];
    juce::String t = "Click to move the edit cursor to " + fmtTime (r.t0) + ". " + r.detail;
    if (r.low) t << " (below min. confidence)";
    if (r.itemGuid.isNotEmpty()) t << "\nItem " << r.itemGuid;
    return t;
}

void FlagEditor::cellClicked (int row, int, const juce::MouseEvent&) { if (modelRow (row) >= 0) proc.jumpTo (modelRow (row)); }
void FlagEditor::returnKeyPressed (int row) { if (modelRow (row) >= 0) proc.jumpTo (modelRow (row)); }

void FlagEditor::timerCallback()
{
    status.setText (proc.statusText(), juce::dontSendNotification);
    sidecar.setText (proc.sidecarInfo(), juce::dontSendNotification);
    nudgeInfo.setText (proc.nudgeInfo(), juce::dontSendNotification);
    if (proc.rowsVersion() != seenVersion)
    {
        seenVersion = proc.rowsVersion();
        rebuildOrder();
    }
}

juce::AudioProcessorEditor* FlagProcessor::createEditor() { return new FlagEditor (*this); }
