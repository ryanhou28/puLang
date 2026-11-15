#pragma once

#include "Player.h"

#include <juce_audio_basics/juce_audio_basics.h>

#include <array>
#include <vector>

namespace pulang
{

// A note the region played, in ticks from the song's start.
struct HeardNote
{
    int64_t start = 0;
    int64_t end = 0;
    int pitch = 0;
    int velocity = 0;
    bool cut = false;   // ended by playback stopping, jumping or a cycle turning
};

// A stretch of the song that was played while reading, in ticks.
struct Stretch
{
    int64_t from = 0;
    int64_t to = 0;
};

// Reads what a printed region plays: the MIDI the host sends into the plugin, placed by the
// playhead, so each note lands on the tick it is written at. Real-time safe once prepared:
// it only appends to storage reserved beforehand, and stops recording when that is full.
class RegionReader
{
public:
    static constexpr size_t maxNotes = 16384;
    static constexpr size_t maxStretches = 4096;

    RegionReader();

    // Off the audio thread, while not reading
    void reset();

    // The audio thread, every block while reading
    void process (const Position& position, int numSamples, double sampleRate, const juce::MidiBuffer& in,
                  int ppq) noexcept;
    // The audio thread, when playback stops: notes still sounding are cut there
    void stop() noexcept;

    const std::vector<HeardNote>& notes() const noexcept { return heard; }
    const std::vector<Stretch>& stretches() const noexcept { return played; }
    bool full() const noexcept { return overflowed; }

private:
    void note (int64_t tick, int pitch, int velocity, bool on) noexcept;
    void closeAll (int64_t tick) noexcept;
    void begin (int64_t tick) noexcept;

    std::vector<HeardNote> heard;
    std::vector<Stretch> played;
    std::array<int64_t, 128> openStart {};
    std::array<int, 128> openVelocity {};
    std::array<bool, 128> open {};
    bool wasPlaying = false;
    bool overflowed = false;
    double expectedBeat = 0.0;
};

} // namespace pulang
