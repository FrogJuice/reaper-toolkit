#pragma once
#include "MasterProcessor.h"

class MasterEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit MasterEditor (MasterProcessor&);
    ~MasterEditor() override { stopTimer(); }
    void paint (juce::Graphics&) override;
    void resized() override;

private:
    void timerCallback() override;
    void refreshProfiles();

    MasterProcessor& proc;
    using SA = juce::AudioProcessorValueTreeState::SliderAttachment;
    using BA = juce::AudioProcessorValueTreeState::ButtonAttachment;

    juce::ComboBox profileBox;
    juce::TextButton rescan { "Rescan" }, apply { "Apply match" }, glue { "Learn from GLUE" };
    juce::ToggleButton learn { "Learn input" }, refine { "Refine loudness" }, ab { "A/B bypass" }, level { "Level-match" };
    juce::Slider eq, width, ceiling, trim, dyn, glueC, sat, excite, exciteHz;
    juce::Label eqL { {}, "EQ amount" }, widthL { {}, "Width amount" }, ceilL { {}, "Ceiling (dBTP)" }, trimL { {}, "Output trim" };
    juce::Label dynL { {}, "Dynamics match" }, glueL { {}, "Glue" }, satL { {}, "Saturation" }, exL { {}, "Excite" },
                exHzL { {}, "Excite from" }, colourHdr { {}, "Colour (not matched, off at 0)" };
    juce::Label info;
    std::unique_ptr<SA> eqA, widthA, ceilA, trimA, dynA, glueCA, satA, exA, exHzA;
    std::unique_ptr<BA> learnA, refineA, abA, levelA;
    juce::Rectangle<int> plotArea;
    int shownProfiles = -1;
};
