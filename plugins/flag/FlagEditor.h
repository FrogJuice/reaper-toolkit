#pragma once
#include <juce_audio_processors/juce_audio_processors.h>
#include "FlagProcessor.h"

// FLAG editor: thresholds and options on top, the flag list below. Click a row (or press Enter) to move
// REAPER's edit cursor there. Everything here runs on the message thread.
class FlagEditor : public juce::AudioProcessorEditor, private juce::TableListBoxModel, private juce::Timer
{
public:
    explicit FlagEditor (FlagProcessor&);
    ~FlagEditor() override;
    void paint (juce::Graphics&) override;
    void resized() override;

private:
    int getNumRows() override;
    void paintRowBackground (juce::Graphics&, int row, int w, int h, bool selected) override;
    void paintCell (juce::Graphics&, int row, int col, int w, int h, bool selected) override;
    void cellClicked (int row, int col, const juce::MouseEvent&) override;
    void returnKeyPressed (int row) override;
    juce::String getCellTooltip (int row, int col) override;
    void sortOrderChanged (int columnId, bool forwards) override;
    void rebuildOrder();                      // display order of proc.rows() for the current sort column
    int modelRow (int displayRow) const;      // display row -> index into proc.rows() (-1 if none)
    void timerCallback() override;
    juce::String cellText (int row, int col) const;

    FlagProcessor& proc;
    using SA = juce::AudioProcessorValueTreeState::SliderAttachment;
    using BA = juce::AudioProcessorValueTreeState::ButtonAttachment;
    using CA = juce::AudioProcessorValueTreeState::ComboBoxAttachment;

    juce::ToggleButton analyze { "Analyze during playback" }, showLow { "Show low confidence" }, showGlue { "Show GLUE flags" };
    juce::Slider pitch, timing, minConf, a4;
    juce::Label pitchL { {}, "Pitch" }, timingL { {}, "Timing" }, minConfL { {}, "Min conf." }, a4L { {}, "A4" }, gridL { {}, "Grid" }, keyL { {}, "Key" };
    juce::ComboBox grid, key;
    juce::TextButton clearB { "Clear" }, exportB { "Export" }, reloadB { "Reload sidecar" };
    juce::TextButton previewB { "Preview nudge" }, applyB { "Apply nudge" };
    juce::Slider nudge;
    juce::Label nudgeL { {}, "Nudge" }, nudgeInfo;
    std::unique_ptr<juce::AudioProcessorValueTreeState::SliderAttachment> aNudge;
    juce::Label status, sidecar;
    juce::TableListBox table;
    juce::TooltipWindow tips { this, 500 };
    std::unique_ptr<SA> aPitch, aTiming, aMinConf, aA4;
    std::unique_ptr<BA> aAnalyze, aShowLow, aShowGlue;
    std::unique_ptr<CA> aGrid, aKey;
    int seenVersion = -1;
    std::vector<int> order;                   // display row -> proc.rows() index
    int sortCol = 0; bool sortFwd = true;     // 0 = the processor's own order (by time)

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (FlagEditor)
};
