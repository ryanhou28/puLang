#pragma once

#include "Part.h"

#include <juce_audio_basics/juce_audio_basics.h>

namespace pulang
{

// A part as a one-track MIDI file, for the DAW to take as a region: notes and controller
// lanes in song ticks, on channel 1, with the part's name as the track's. No tempo: the
// DAW places events by beat, at its own tempo, as the plugin plays them.
//
// Logic drops the empty time before a file's first event when it imports one, which would
// shift a part that starts after the downbeat. A controller with no meaning (CC 110 at 0) on
// the first tick keeps the region starting where the song does.
juce::MidiFile midiFileFor (const Part& part);

// Write it where a drag can hand it to the DAW, named after the song and the part.
juce::File writePrintFile (const Part& part, const juce::String& title);

} // namespace pulang
