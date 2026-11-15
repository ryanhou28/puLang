#pragma once

#include "PluginProcessor.h"

namespace pulang
{

// Drag this onto a track to print the part there as a region. The drag carries the part
// as a MIDI file, so the DAW makes the region itself, wherever it is dropped.
class PrintHandle : public juce::Component
{
public:
    explicit PrintHandle (PulangLiveProcessor&);

    void paint (juce::Graphics&) override;
    void mouseDown (const juce::MouseEvent&) override;
    void mouseDrag (const juce::MouseEvent&) override;

    std::function<void()> onPrinted;

private:
    PulangLiveProcessor& live;
    bool dragging = false;
};

// Which part this track plays, where the song is served from, and what state it is in.
// A test-plugin window: the compose page is one click away in the browser for now.
class PulangLiveEditor : public juce::AudioProcessorEditor, private juce::Timer
{
public:
    explicit PulangLiveEditor (PulangLiveProcessor&);

    void paint (juce::Graphics&) override;
    void resized() override;

private:
    void timerCallback() override;
    void refreshParts (const PulangLiveProcessor::Status&);

    PulangLiveProcessor& live;
    juce::Label title, partLabel, serverLabel, state, detail;
    juce::ComboBox partBox;
    juce::TextEditor serverBox;
    PrintHandle printHandle { live };
    juce::TextButton printedButton { "Live" };
    juce::TextButton readButton { "Read edits" };
    juce::TextButton composeButton { "Open compose page" };
    juce::StringArray shownParts;
    juce::String shownTrack, shownChosen;

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (PulangLiveEditor)
};

} // namespace pulang
