#pragma once

#include <juce_core/juce_core.h>

#include <cstdint>
#include <memory>
#include <vector>

namespace pulang
{

// A note in ticks from the start of the song. `end` is always after `start`.
struct Note
{
    int64_t start = 0;
    int64_t end = 1;
    int pitch = 60;
    int velocity = 100;
};

// A controller value from 0 to 1, held until the next point.
struct Point
{
    int64_t tick = 0;
    float value = 0.0f;
};

enum class LaneKind { controlChange, pitchBend, pressure };

struct Lane
{
    LaneKind kind = LaneKind::controlChange;
    int number = 0;              // the controller number, for controlChange
    std::vector<Point> points;   // by tick
};

// One part of the song, as `pulang serve` sends it from /live/part. Built and freed
// off the audio thread; the player only reads it.
struct Part
{
    juce::String name;
    int ppq = 960;
    int version = 0;
    std::vector<Note> notes;   // by start
    std::vector<Lane> lanes;
    int64_t longest = 0;       // the longest note, so a chase need not scan the whole part
};

// The part in a /live/part response, or nullptr when the response holds none (the
// name matches no part of the song, or the song has never compiled).
std::unique_ptr<Part> partFromResponse (const juce::var& response);

} // namespace pulang
