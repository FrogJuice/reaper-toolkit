#include "MasterEditor.h"

MasterEditor::MasterEditor (MasterProcessor& p) : AudioProcessorEditor (p), proc (p)
{
    addAndMakeVisible (profileBox);
    profileBox.onChange = [this]
    {
        const int idx = profileBox.getSelectedItemIndex();
        if (idx >= 0)
        {
            auto* prm = proc.apvts.getParameter ("profile");
            prm->setValueNotifyingHost (prm->convertTo0to1 ((float) idx));
        }
    };
    for (auto* c : std::initializer_list<juce::Component*> { &rescan, &apply, &learn, &refine, &ab, &level, &info, &eqL, &widthL, &ceilL, &trimL,
                                                                 &dynL, &glueL, &satL, &exL, &exHzL, &colourHdr })
        addAndMakeVisible (c);
    rescan.onClick = [this] { proc.rescanProfiles(); shownProfiles = -1; refreshProfiles(); };
    addAndMakeVisible (glue);
    glue.setTooltip ("Ask GLUE to render and analyse the whole mix (needs 'python -m tk_glue.watch' running), then use it as the learned input");
    glue.onClick = [this] { proc.requestGlueMix(); };
    apply.onClick = [this] { proc.triggerApply(); };
    colourHdr.setFont (juce::FontOptions (12.0f, juce::Font::italic));
    colourHdr.setColour (juce::Label::textColourId, juce::Colours::grey);
    dyn.setTooltip ("Compresses the song's loud sections so its short-term loudness spread moves toward the profile's (0 = off)");
    glueC.setTooltip ("Gentle 2:1 bus compression (30 ms attack, 200 ms release) with automatic makeup");
    sat.setTooltip ("Warm asymmetric saturation, 4x oversampled");
    excite.setTooltip ("Adds upper harmonics generated from the band above 'Excite from'");
    for (auto* s : { &eq, &width, &ceiling, &trim, &dyn, &glueC, &sat, &excite, &exciteHz })
    {
        s->setSliderStyle (juce::Slider::LinearHorizontal);
        s->setTextBoxStyle (juce::Slider::TextBoxRight, false, 70, 20);
        addAndMakeVisible (s);
    }
    eqA = std::make_unique<SA> (proc.apvts, "eq", eq);
    widthA = std::make_unique<SA> (proc.apvts, "width", width);
    ceilA = std::make_unique<SA> (proc.apvts, "ceiling", ceiling);
    trimA = std::make_unique<SA> (proc.apvts, "trim", trim);
    dynA = std::make_unique<SA> (proc.apvts, "dyn", dyn);
    glueCA = std::make_unique<SA> (proc.apvts, "gluecomp", glueC);
    satA = std::make_unique<SA> (proc.apvts, "sat", sat);
    exA = std::make_unique<SA> (proc.apvts, "excite", excite);
    exHzA = std::make_unique<SA> (proc.apvts, "excitefreq", exciteHz);
    learnA = std::make_unique<BA> (proc.apvts, "learn", learn);
    refineA = std::make_unique<BA> (proc.apvts, "refine", refine);
    abA = std::make_unique<BA> (proc.apvts, "ab", ab);
    levelA = std::make_unique<BA> (proc.apvts, "levelmatch", level);
    info.setJustificationType (juce::Justification::topLeft);
    info.setFont (juce::FontOptions (13.0f));
    refreshProfiles();
    setSize (640, 640);
    startTimerHz (5);
}

void MasterEditor::refreshProfiles()
{
    const auto& files = proc.profileFiles();
    if (files.size() != shownProfiles)
    {
        profileBox.clear (juce::dontSendNotification);
        for (int i = 0; i < files.size(); ++i)
            profileBox.addItem (files[i].getFileNameWithoutExtension().upToLastOccurrenceOf (".profile", false, false), i + 1);
        shownProfiles = files.size();
    }
    auto* prm = proc.apvts.getParameter ("profile");
    profileBox.setSelectedItemIndex ((int) prm->convertFrom0to1 (prm->getValue()), juce::dontSendNotification);
    if (files.isEmpty()) profileBox.setTextWhenNothingSelected ("No profiles in " + tk::master::profilesDirectory().getFullPathName());
}

void MasterEditor::timerCallback()
{
    refreshProfiles();
    const auto& m = proc.currentMatch();
    juce::String t;
    t << proc.statusText() << "\n\n";
    if (auto in = proc.inputLufs()) t << juce::String::formatted ("Input  %.1f LUFS\n", *in);
    if (m.valid)
    {
        t << juce::String::formatted ("Target %.1f LUFS    match gain %+.1f dB    refine trim %+.2f dB\n",
                                      m.targetLufs, m.gainDb, proc.refineTrimDb());
        t << juce::String::formatted ("Spectral error before match: %.2f dB\n", m.spectralErrorBeforeDb);
        if (m.dynRatio > 1.0)
            t << juce::String::formatted ("Dynamics: loudness spread %.1f LU -> profile %.1f LU: %.2f:1 above %.1f LUFS\n",
                                          m.inputSpreadLu, m.profileSpreadLu, m.dynRatio, m.dynThresholdDb);
        else if (m.profileSpreadLu > 0)
            t << juce::String::formatted ("Dynamics: loudness spread %.1f LU, profile %.1f LU: no compression needed\n",
                                          m.inputSpreadLu, m.profileSpreadLu);
    }
    t << juce::String::formatted ("GR  dynamics %.1f  glue %.1f (makeup %+.1f)  limiter %.1f dB    latency %d samples",
                                  proc.dynGainReductionDb(), proc.glueGainReductionDb(), proc.glueMakeup(),
                                  proc.gainReductionDb(), proc.latencySamples());
    info.setText (t, juce::dontSendNotification);
    repaint (plotArea);
}

void MasterEditor::paint (juce::Graphics& g)
{
    g.fillAll (juce::Colour (0xff1e2126));
    g.setColour (juce::Colours::white);
    g.setFont (juce::FontOptions (18.0f, juce::Font::bold));
    g.drawText ("TK Master", 12, 6, 200, 26, juce::Justification::left);

    auto r = plotArea.toFloat();
    g.setColour (juce::Colour (0xff2a2e35));
    g.fillRect (r);
    const auto& m = proc.currentMatch();
    const auto& fc = tk::analysis::bandCenters();
    auto xOf = [&] (double f) { return r.getX() + (float) (std::log2 (f / 20.0) / std::log2 (1000.0)) * r.getWidth(); };
    auto yOf = [&] (double db) { return r.getCentreY() - (float) (db / 12.0) * r.getHeight() * 0.5f; };
    g.setColour (juce::Colours::grey.withAlpha (0.5f));
    g.drawHorizontalLine ((int) yOf (0), r.getX(), r.getRight());
    g.setFont (11.0f);
    for (double f : { 100.0, 1000.0, 10000.0 })
    {
        g.drawVerticalLine ((int) xOf (f), r.getY(), r.getBottom());
        g.drawText (f >= 1000 ? juce::String ((int) (f / 1000)) + "k" : juce::String ((int) f), (int) xOf (f) + 2, (int) r.getBottom() - 14, 30, 12, juce::Justification::left);
    }
    g.drawText ("+12 dB", (int) r.getX() + 2, (int) r.getY() + 1, 50, 12, juce::Justification::left);
    if (! m.valid) return;
    auto curve = [&] (const tk::master::BandArray& v, juce::Colour c)
    {
        juce::Path p;
        for (int b = 0; b < tk::master::kBands; ++b)
        {
            const double f = fc[(size_t) b];
            if (f < 20 || f > 20000) continue;
            const float x = xOf (f), y = juce::jlimit (r.getY(), r.getBottom(), yOf (v[(size_t) b]));
            if (p.isEmpty()) p.startNewSubPath (x, y); else p.lineTo (x, y);
        }
        g.setColour (c);
        g.strokePath (p, juce::PathStrokeType (2.0f));
    };
    curve (m.sideDb, juce::Colour (0xffe0a040));
    curve (m.midDb, juce::Colour (0xff50c0f0));
    g.setColour (juce::Colour (0xff50c0f0)); g.drawText ("mid", (int) r.getRight() - 70, (int) r.getY() + 2, 30, 12, juce::Justification::left);
    g.setColour (juce::Colour (0xffe0a040)); g.drawText ("side", (int) r.getRight() - 38, (int) r.getY() + 2, 34, 12, juce::Justification::left);
}

void MasterEditor::resized()
{
    auto r = getLocalBounds().reduced (12);
    r.removeFromTop (28);
    auto row = r.removeFromTop (26);
    profileBox.setBounds (row.removeFromLeft (360));
    row.removeFromLeft (6);
    rescan.setBounds (row.removeFromLeft (70));
    row.removeFromLeft (6);
    glue.setBounds (row.removeFromLeft (140));
    r.removeFromTop (8);
    row = r.removeFromTop (26);
    learn.setBounds (row.removeFromLeft (120));
    apply.setBounds (row.removeFromLeft (110).reduced (2, 0));
    row.removeFromLeft (10);
    refine.setBounds (row.removeFromLeft (140));
    ab.setBounds (row.removeFromLeft (110));
    level.setBounds (row);
    r.removeFromTop (8);
    for (auto [s, l] : { std::pair { &eq, &eqL }, { &width, &widthL }, { &dyn, &dynL }, { &ceiling, &ceilL }, { &trim, &trimL } })
    {
        row = r.removeFromTop (24);
        l->setBounds (row.removeFromLeft (110));
        s->setBounds (row);
    }
    colourHdr.setBounds (r.removeFromTop (20));
    for (auto [s, l] : { std::pair { &glueC, &glueL }, { &sat, &satL }, { &excite, &exL }, { &exciteHz, &exHzL } })
    {
        row = r.removeFromTop (24);
        l->setBounds (row.removeFromLeft (110));
        s->setBounds (row);
    }
    r.removeFromTop (8);
    plotArea = r.removeFromTop (130);
    r.removeFromTop (6);
    info.setBounds (r);
}
