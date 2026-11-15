#include "Player.h"

#include <algorithm>
#include <cmath>

namespace pulang
{

static constexpr uint8_t noteOnStatus = 0x90 | (Player::channel - 1);
static constexpr uint8_t noteOffStatus = 0x80 | (Player::channel - 1);
static constexpr uint8_t controlStatus = 0xB0 | (Player::channel - 1);
static constexpr uint8_t pressureStatus = 0xD0 | (Player::channel - 1);
static constexpr uint8_t bendStatus = 0xE0 | (Player::channel - 1);

enum Order { offOrder = 0, laneOrder = 1, onOrder = 2, lateOffOrder = 3 };

void Player::setPart (const Part* newPart) noexcept
{
    part = newPart;
    needsJump = true;
}

void Player::push (int sample, int order, uint8_t a, uint8_t b, uint8_t c, int size) noexcept
{
    if (numEvents >= maxEvents)
        return;
    auto& e = events[static_cast<size_t> (numEvents)];
    e.sample = sample;
    e.order = order;
    e.sequence = numEvents;
    e.bytes[0] = a;
    e.bytes[1] = b;
    e.bytes[2] = c;
    e.size = size;
    ++numEvents;
}

void Player::flush (juce::MidiBuffer& out) noexcept
{
    std::sort (events.begin(), events.begin() + numEvents, [] (const Event& x, const Event& y) {
        if (x.sample != y.sample) return x.sample < y.sample;
        if (x.order != y.order) return x.order < y.order;
        return x.sequence < y.sequence;
    });
    for (int i = 0; i < numEvents; ++i)
    {
        const auto& e = events[static_cast<size_t> (i)];
        out.addEvent (e.bytes, e.size, e.sample);
    }
    numEvents = 0;
}

void Player::endAll (int sample) noexcept
{
    for (int i = 0; i < numActive; ++i)
        push (sample, offOrder, noteOffStatus, static_cast<uint8_t> (active[static_cast<size_t> (i)].pitch), 0, 3);
    numActive = 0;
}

void Player::stopAll (juce::MidiBuffer& out, int sample) noexcept
{
    endAll (sample);
    flush (out);
    needsJump = true;
}

void Player::startNote (const Note& note, int sample) noexcept
{
    // The same key again: end the one sounding, or its note-off would end this one.
    for (int i = numActive - 1; i >= 0; --i)
    {
        auto& sounding = active[static_cast<size_t> (i)];
        if (sounding.pitch != note.pitch)
            continue;
        if (sounding.onSample == sample)
        {
            // Struck on this very sample already: one strike, held as long as either
            sounding.end = std::max (sounding.end, note.end);
            return;
        }
        push (sample, offOrder, noteOffStatus, static_cast<uint8_t> (note.pitch), 0, 3);
        active[static_cast<size_t> (i)] = active[static_cast<size_t> (--numActive)];
    }
    if (numActive == maxActive)
    {
        push (sample, offOrder, noteOffStatus, static_cast<uint8_t> (active[0].pitch), 0, 3);
        active[0] = active[static_cast<size_t> (--numActive)];
    }
    active[static_cast<size_t> (numActive++)] = { note.pitch, note.end, sample };
    push (sample, onOrder, noteOnStatus, static_cast<uint8_t> (note.pitch), static_cast<uint8_t> (note.velocity), 3);
}

void Player::sendLane (const Lane& lane, float value, int sample) noexcept
{
    switch (lane.kind)
    {
        case LaneKind::controlChange:
            push (sample, laneOrder, controlStatus, static_cast<uint8_t> (lane.number),
                  static_cast<uint8_t> (std::lround (value * 127.0f)), 3);
            break;
        case LaneKind::pressure:
            push (sample, laneOrder, pressureStatus, static_cast<uint8_t> (std::lround (value * 127.0f)), 0, 2);
            break;
        case LaneKind::pitchBend:
        {
            const auto bend = static_cast<int> (std::lround (value * 16383.0f));
            push (sample, laneOrder, bendStatus, static_cast<uint8_t> (bend & 0x7f), static_cast<uint8_t> ((bend >> 7) & 0x7f), 3);
            break;
        }
    }
}

void Player::seek (double beat) noexcept
{
    const double tick = beat * part->ppq;
    const auto& notes = part->notes;
    noteCursor = static_cast<size_t> (std::lower_bound (notes.begin(), notes.end(), tick,
                                                        [] (const Note& n, double t) { return static_cast<double> (n.start) < t; })
                                      - notes.begin());
    const auto lanes = std::min (part->lanes.size(), static_cast<size_t> (maxLanes));
    for (size_t i = 0; i < lanes; ++i)
    {
        const auto& points = part->lanes[i].points;
        laneCursor[i] = static_cast<size_t> (std::lower_bound (points.begin(), points.end(), tick,
                                                               [] (const Point& p, double t) { return static_cast<double> (p.tick) < t; })
                                             - points.begin());
    }
}

void Player::chase (double beat, int sample) noexcept
{
    const double tick = beat * part->ppq;
    const auto& notes = part->notes;
    const double earliest = tick - static_cast<double> (part->longest);
    auto first = std::lower_bound (notes.begin(), notes.begin() + static_cast<std::ptrdiff_t> (noteCursor), earliest,
                                   [] (const Note& n, double t) { return static_cast<double> (n.start) < t; });
    for (auto it = first; it != notes.begin() + static_cast<std::ptrdiff_t> (noteCursor); ++it)
        if (static_cast<double> (it->end) > tick)
            startNote (*it, sample);

    // Each lane at the value it holds here, and a bend at rest if none has been drawn yet
    const auto lanes = std::min (part->lanes.size(), static_cast<size_t> (maxLanes));
    for (size_t i = 0; i < lanes; ++i)
    {
        const auto& lane = part->lanes[i];
        if (laneCursor[i] > 0)
            sendLane (lane, lane.points[laneCursor[i] - 1].value, sample);
        else if (lane.kind == LaneKind::pitchBend)
            sendLane (lane, 0.5f, sample);
    }
}

void Player::jump (double beat, int sample) noexcept
{
    endAll (sample);
    seek (beat);
    chase (beat, sample);
}

void Player::render (double fromBeat, double toBeat, int fromSample, int toSample, double beatsPerSample) noexcept
{
    if (toSample <= fromSample)
        return;
    const double ppq = part->ppq;
    const double fromTick = fromBeat * ppq;
    const double toTick = toBeat * ppq;
    auto sampleAt = [&] (int64_t tick) {
        // The small allowance keeps an event that lands on a sample from rounding to the one before
        const double s = fromSample + (static_cast<double> (tick) / ppq - fromBeat) / beatsPerSample;
        return juce::jlimit (fromSample, toSample - 1, static_cast<int> (std::floor (s + 1.0e-6)));
    };

    const auto& notes = part->notes;
    while (noteCursor < notes.size() && static_cast<double> (notes[noteCursor].start) < toTick)
    {
        const auto& note = notes[noteCursor++];
        if (static_cast<double> (note.start) >= fromTick)
            startNote (note, sampleAt (note.start));
    }

    for (int i = numActive - 1; i >= 0; --i)
    {
        const auto a = active[static_cast<size_t> (i)];
        if (static_cast<double> (a.end) >= toTick)
            continue;
        auto at = sampleAt (a.end);
        auto order = static_cast<int> (offOrder);
        if (a.onSample >= 0 && at <= a.onSample)
        {
            at = a.onSample;          // shorter than a sample: still after its own note-on
            order = lateOffOrder;
        }
        push (at, order, noteOffStatus, static_cast<uint8_t> (a.pitch), 0, 3);
        active[static_cast<size_t> (i)] = active[static_cast<size_t> (--numActive)];
    }

    const auto lanes = std::min (part->lanes.size(), static_cast<size_t> (maxLanes));
    for (size_t i = 0; i < lanes; ++i)
    {
        const auto& lane = part->lanes[i];
        auto& cursor = laneCursor[i];
        while (cursor < lane.points.size() && static_cast<double> (lane.points[cursor].tick) < toTick)
        {
            const auto& point = lane.points[cursor++];
            if (static_cast<double> (point.tick) >= fromTick)
                sendLane (lane, point.value, sampleAt (point.tick));
        }
    }
}

void Player::process (const Position& position, int numSamples, double sampleRate, juce::MidiBuffer& out) noexcept
{
    if (numSamples <= 0 || sampleRate <= 0.0)
        return;

    if (part == nullptr || ! position.valid || ! position.playing || position.bpm <= 0.0)
    {
        endAll (0);
        flush (out);
        wasPlaying = false;
        needsJump = true;
        return;
    }

    const double beatsPerSample = position.bpm / 60.0 / sampleRate;
    const double blockBeats = numSamples * beatsPerSample;
    const double start = position.ppq;
    const double tolerance = 2.0 / part->ppq;

    // Notes carried over from the last block started before this one
    for (int i = 0; i < numActive; ++i)
        active[static_cast<size_t> (i)].onSample = -1;

    if (needsJump || ! wasPlaying || std::abs (start - expectedBeat) > tolerance)
        jump (start, 0);
    needsJump = false;

    const bool cycles = position.looping && position.loopEnd > position.loopStart
                        && start < position.loopEnd && start + blockBeats > position.loopEnd;
    const int split = cycles ? static_cast<int> (std::ceil ((position.loopEnd - start) / beatsPerSample)) : numSamples;

    if (cycles && split < numSamples)
    {
        // The cycle ends inside this block: play to its end, then from its start
        render (start, position.loopEnd, 0, split, beatsPerSample);
        jump (position.loopStart, split);
        const double rest = (numSamples - split) * beatsPerSample;
        render (position.loopStart, position.loopStart + rest, split, numSamples, beatsPerSample);
        expectedBeat = position.loopStart + rest;
    }
    else
    {
        render (start, start + blockBeats, 0, numSamples, beatsPerSample);
        expectedBeat = start + blockBeats;
    }
    wasPlaying = true;
    flush (out);
}

} // namespace pulang
