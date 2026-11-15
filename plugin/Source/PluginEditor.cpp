#include "PluginEditor.h"

#include "PrintMidi.h"

namespace pulang
{

namespace colours
{
    const juce::Colour background { 0xff101216 };
    const juce::Colour panel { 0xff1e222a };
    const juce::Colour ink { 0xffe6e9ef };
    const juce::Colour dim { 0xff8b93a7 };
    const juce::Colour ok { 0xff3fae5a };
    const juce::Colour warn { 0xffe8a13a };
    const juce::Colour bad { 0xffe05c5c };
}

static constexpr int followTrackId = 1;

// -----------------------------------------------------------------------------

PrintHandle::PrintHandle (PulangLiveProcessor& p) : live (p)
{
    setTitle ("Drag to a track to print");
    setDescription ("Drag onto a track to print this part there as a region");
    setMouseCursor (juce::MouseCursor::DraggingHandCursor);
}

void PrintHandle::paint (juce::Graphics& g)
{
    const auto area = getLocalBounds().toFloat().reduced (0.5f);
    g.setColour (colours::panel.brighter (0.15f));
    g.fillRoundedRectangle (area, 4.0f);
    g.setColour (colours::dim);
    g.drawRoundedRectangle (area, 4.0f, 1.0f);
    g.setColour (colours::ink);
    g.setFont (juce::Font (juce::FontOptions (13.0f)));
    g.drawText (juce::String::fromUTF8 ("\u2193 Drag to a track to print"), getLocalBounds(), juce::Justification::centred);
}

void PrintHandle::mouseDown (const juce::MouseEvent&) { dragging = false; }

void PrintHandle::mouseDrag (const juce::MouseEvent& e)
{
    if (dragging || e.getDistanceFromDragStart() < 4)
        return;
    const auto part = live.partToPrint();
    if (part == nullptr || (part->notes.empty() && part->lanes.empty()))
        return;
    const auto file = writePrintFile (*part, live.getStatus().title);
    if (! file.existsAsFile())
        return;
    dragging = true;
    juce::DragAndDropContainer::performExternalDragDropOfFiles ({ file.getFullPathName() }, false, this, [this] {
        dragging = false;
        if (onPrinted)
            onPrinted();
    });
}

// -----------------------------------------------------------------------------

PulangLiveEditor::PulangLiveEditor (PulangLiveProcessor& p) : AudioProcessorEditor (p), live (p)
{
    title.setText ("puLang Live", juce::dontSendNotification);
    title.setFont (juce::Font (juce::FontOptions (18.0f, juce::Font::bold)));
    title.setColour (juce::Label::textColourId, colours::ink);

    for (auto* label : { &partLabel, &serverLabel })
        label->setColour (juce::Label::textColourId, colours::dim);
    partLabel.setText ("Part", juce::dontSendNotification);
    serverLabel.setText ("Song server", juce::dontSendNotification);

    state.setFont (juce::Font (juce::FontOptions (14.0f, juce::Font::bold)));
    detail.setColour (juce::Label::textColourId, colours::dim);
    detail.setJustificationType (juce::Justification::topLeft);

    partBox.onChange = [this] {
        const auto id = partBox.getSelectedId();
        live.choosePart (id == followTrackId || id == 0 ? juce::String() : partBox.getText());
    };

    serverBox.setText (live.getServer(), false);
    serverBox.onReturnKey = [this] { live.setServer (serverBox.getText()); };
    serverBox.onFocusLost = [this] { live.setServer (serverBox.getText()); };

    composeButton.onClick = [this] { juce::URL (live.getServer() + "/compose").launchInDefaultBrowser(); };

    // A drag that ends hands the part to the DAW: from then on its region plays it
    printHandle.onPrinted = [this] { live.setPrinted (true); };
    printedButton.setClickingTogglesState (true);
    printedButton.setTooltip ("Live plays the song from puLang; Printed lets the region on this track play it");
    printedButton.onClick = [this] { live.setPrinted (printedButton.getToggleState()); };

    // Edits made in the region come back to the song: arm, play the bars you changed, stop
    readButton.setTooltip ("Play the printed region and stop: its edits are kept in the song");
    readButton.onClick = [this] {
        if (live.getStatus().reading == 1)
            live.cancelReading();
        else
            live.startReading();
    };

    for (auto* c : std::initializer_list<juce::Component*> { &title, &partLabel, &serverLabel, &state, &detail,
                                                             &partBox, &serverBox, &printHandle, &printedButton,
                                                             &readButton, &composeButton })
        addAndMakeVisible (c);

    setSize (460, 316);
    timerCallback();
    startTimerHz (5);
}

void PulangLiveEditor::paint (juce::Graphics& g)
{
    g.fillAll (colours::background);
    g.setColour (colours::panel);
    g.fillRoundedRectangle (getLocalBounds().reduced (10).withTrimmedTop (44).toFloat(), 6.0f);
}

void PulangLiveEditor::resized()
{
    auto area = getLocalBounds().reduced (18, 12);
    title.setBounds (area.removeFromTop (28));
    area.removeFromTop (14);

    auto row = area.removeFromTop (26);
    partLabel.setBounds (row.removeFromLeft (100));
    partBox.setBounds (row);
    area.removeFromTop (8);

    row = area.removeFromTop (26);
    serverLabel.setBounds (row.removeFromLeft (100));
    serverBox.setBounds (row);
    area.removeFromTop (12);

    state.setBounds (area.removeFromTop (22));
    auto bottom = area.removeFromBottom (28);
    composeButton.setBounds (bottom.removeFromRight (140));
    bottom.removeFromRight (8);
    printedButton.setBounds (bottom.removeFromRight (82));
    bottom.removeFromRight (8);
    printHandle.setBounds (bottom);
    area.removeFromBottom (8);
    readButton.setBounds (area.removeFromBottom (28).removeFromLeft (186));
    area.removeFromBottom (8);
    detail.setBounds (area);
}

void PulangLiveEditor::refreshParts (const PulangLiveProcessor::Status& s)
{
    if (s.parts == shownParts && s.trackName == shownTrack && s.chosen == shownChosen)
        return;
    shownParts = s.parts;
    shownTrack = s.trackName;
    shownChosen = s.chosen;

    partBox.clear (juce::dontSendNotification);
    partBox.addItem ("Follow track name" + (s.trackName.isNotEmpty() ? " (" + s.trackName + ")" : juce::String()),
                     followTrackId);
    for (int i = 0; i < s.parts.size(); ++i)
        partBox.addItem (s.parts[i], followTrackId + 1 + i);
    if (s.chosen.isNotEmpty() && ! s.parts.contains (s.chosen))
        partBox.addItem (s.chosen, followTrackId + 1 + s.parts.size());

    const auto index = s.chosen.isEmpty() ? -1 : s.parts.indexOf (s.chosen);
    partBox.setSelectedId (s.chosen.isEmpty() ? followTrackId
                                              : followTrackId + 1 + (index >= 0 ? index : s.parts.size()),
                           juce::dontSendNotification);
}

void PulangLiveEditor::timerCallback()
{
    const auto s = live.getStatus();
    refreshParts (s);

    juce::String headline, lines;
    juce::Colour colour = colours::ok;

    if (! s.connected)
    {
        colour = s.notes > 0 ? colours::warn : colours::bad;
        headline = s.notes > 0 ? "Playing the saved copy of " + s.playingPart : "No song server";
        lines << "Can't reach " << s.server << (s.unreachable.isNotEmpty() ? " (" + s.unreachable + ")" : juce::String())
              << ".\nRun:  pulang serve song.py";
    }
    else if (s.notes == 0)
    {
        colour = colours::warn;
        headline = s.playingPart.isEmpty() ? "Pick a part" : "No part named \"" + s.playingPart + "\"";
        lines << s.title << " has " << s.parts.joinIntoString (", ");
    }
    else
    {
        headline = "Playing " + s.playingPart;
        lines << s.title << "  ·  " << s.notes << " notes  ·  compile " << s.version;
    }

    if (s.error.isNotEmpty())
    {
        colour = colours::bad;
        headline = "The song doesn't compile: still playing the last version";
        lines << "\n" << s.error.trim().fromLastOccurrenceOf ("\n", false, false);
    }

    if (s.printed)
    {
        colour = colours::dim;
        headline = "Printed: the region on this track plays " + s.playingPart;
        lines = {};
        const bool stale = s.printedBuild.isNotEmpty() && s.build.isNotEmpty() && s.printedBuild != s.build;
        if (stale)
        {
            colour = colours::warn;
            lines << "The song has changed since this part was printed. Drag again to print\n"
                     "the new version, or go Live to hear it from puLang.";
        }
        else
        {
            lines << "Live plays the song from puLang again; drag again to reprint.";
        }

        if (s.reading == 1)
        {
            colour = colours::warn;
            headline = "Reading the region: play the bars you changed, then stop";
        }
        else if (s.reading == 2)
        {
            colour = colours::warn;
            headline = "Reading the region... stop playback to keep its edits";
        }
        else if (s.reading == 3)
        {
            headline = "Sending what the region played to the song...";
        }
        // What the last reading kept, until the song moves on from it
        if (s.pullResult.isNotEmpty() && (s.pullFailed || ! stale))
        {
            if (s.pullFailed)
                colour = colours::bad;
            lines = s.pullResult;
        }
    }

    if (live.isHostPlaying())
        lines << "\nbeat " << juce::String (live.hostBeat(), 2);

    readButton.setVisible (s.printed);
    readButton.setEnabled (s.reading == 0 || s.reading == 1);
    readButton.setButtonText (s.reading == 1 ? "Cancel reading" : "Read edits");
    printedButton.setToggleState (s.printed, juce::dontSendNotification);
    printedButton.setButtonText (s.printed ? "Printed" : "Live");

    state.setColour (juce::Label::textColourId, colour);
    state.setText (headline, juce::dontSendNotification);
    detail.setText (lines, juce::dontSendNotification);
}

} // namespace pulang
