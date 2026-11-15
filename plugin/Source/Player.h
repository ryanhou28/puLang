#pragma once

#include "Part.h"

#include <juce_audio_basics/juce_audio_basics.h>

#include <array>

namespace pulang
{

// Where the host's playhead is, for one block.
struct Position
{
    bool valid = false;     // the host gave a position in beats
    bool playing = false;
    bool looping = false;
    double ppq = 0.0;       // quarter notes from the start of the song, at the block's first sample
    double bpm = 120.0;
    double loopStart = 0.0;
    double loopEnd = 0.0;
};

// Plays a part from the host's playhead. Real-time safe: it never allocates or locks.
//
// The host owns time. Each block the player renders the notes whose starts fall inside
// it, ends the notes whose ends do, and treats any discontinuity (start, a locate, a
// cycle jump, a new part) as a jump: every sounding note stops, and the notes already
// under the playhead start again at once, so a loop that starts in a held chord plays it.
class Player
{
public:
    static constexpr int channel = 1;

    // Play `part` from the next block, as if the playhead had jumped. nullptr is silence.
    void setPart (const Part* newPart) noexcept;
    const Part* getPart() const noexcept { return part; }

    void process (const Position& position, int numSamples, double sampleRate, juce::MidiBuffer& out) noexcept;

    // Every sounding note off, at `sample`.
    void stopAll (juce::MidiBuffer& out, int sample) noexcept;

    int sounding() const noexcept { return numActive; }

private:
    struct Active
    {
        int pitch;
        int64_t end;
        int onSample;   // where it started in this block, or -1
    };

    struct Event
    {
        int sample;
        int order;      // offs, then controllers, then ons, then an off that follows its own on
        int sequence;
        uint8_t bytes[3];
        int size;
    };

    static constexpr int maxActive = 256;
    static constexpr int maxEvents = 4096;
    static constexpr int maxLanes = 64;

    void jump (double beat, int sample) noexcept;
    void seek (double beat) noexcept;
    void chase (double beat, int sample) noexcept;
    void render (double fromBeat, double toBeat, int fromSample, int toSample, double beatsPerSample) noexcept;
    void endAll (int sample) noexcept;
    void startNote (const Note& note, int sample) noexcept;
    void sendLane (const Lane& lane, float value, int sample) noexcept;
    void push (int sample, int order, uint8_t a, uint8_t b, uint8_t c, int size) noexcept;
    void flush (juce::MidiBuffer& out) noexcept;

    const Part* part = nullptr;
    bool needsJump = true;
    bool wasPlaying = false;
    double expectedBeat = 0.0;

    size_t noteCursor = 0;
    std::array<size_t, maxLanes> laneCursor {};

    std::array<Active, maxActive> active {};
    int numActive = 0;

    std::array<Event, maxEvents> events {};
    int numEvents = 0;
};

} // namespace pulang
