#include "PrintMidi.h"

#include <cmath>

namespace pulang
{

static constexpr int channel = 1;
static constexpr int paddingController = 110;

juce::MidiFile midiFileFor (const Part& part)
{
    juce::MidiMessageSequence track;
    track.addEvent (juce::MidiMessage::textMetaEvent (3, part.name), 0.0);

    int64_t first = -1;
    for (const auto& n : part.notes)
        first = first < 0 ? n.start : std::min (first, n.start);
    for (const auto& lane : part.lanes)
        if (! lane.points.empty())
            first = first < 0 ? lane.points.front().tick : std::min (first, lane.points.front().tick);
    if (first != 0)
        track.addEvent (juce::MidiMessage::controllerEvent (channel, paddingController, 0), 0.0);

    for (const auto& n : part.notes)
    {
        track.addEvent (juce::MidiMessage::noteOn (channel, n.pitch, static_cast<juce::uint8> (n.velocity)),
                        static_cast<double> (n.start));
        track.addEvent (juce::MidiMessage::noteOff (channel, n.pitch), static_cast<double> (n.end));
    }
    for (const auto& lane : part.lanes)
    {
        for (const auto& p : lane.points)
        {
            const auto at = static_cast<double> (p.tick);
            switch (lane.kind)
            {
                case LaneKind::controlChange:
                    track.addEvent (juce::MidiMessage::controllerEvent (channel, lane.number,
                                                                        static_cast<int> (std::lround (p.value * 127.0f))), at);
                    break;
                case LaneKind::pressure:
                    track.addEvent (juce::MidiMessage::channelPressureChange (channel, static_cast<int> (std::lround (p.value * 127.0f))), at);
                    break;
                case LaneKind::pitchBend:
                    track.addEvent (juce::MidiMessage::pitchWheel (channel, static_cast<int> (std::lround (p.value * 16383.0f))), at);
                    break;
            }
        }
    }
    track.sort();
    track.updateMatchedPairs();
    if (track.getNumEvents() > 0)
        track.addEvent (juce::MidiMessage::endOfTrack(), track.getEndTime());

    juce::MidiFile file;
    file.setTicksPerQuarterNote (part.ppq);
    file.addTrack (track);
    return file;
}

juce::File writePrintFile (const Part& part, const juce::String& title)
{
    const auto folder = juce::File::getSpecialLocation (juce::File::userHomeDirectory)
                            .getChildFile ("Library/Caches/puLang/print");
    folder.createDirectory();
    const auto name = juce::File::createLegalFileName ((title.isNotEmpty() ? title + " - " : juce::String()) + part.name);
    auto file = folder.getChildFile (name + ".mid");
    file.deleteFile();
    juce::FileOutputStream out (file);
    if (! out.openedOk())
        return {};
    midiFileFor (part).writeTo (out, 1);
    out.flush();
    return file;
}

} // namespace pulang
