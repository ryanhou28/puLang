#include "RegionReader.h"

#include <cmath>

namespace pulang
{

RegionReader::RegionReader()
{
    heard.reserve (maxNotes);
    played.reserve (maxStretches);
}

void RegionReader::reset()
{
    heard.clear();
    played.clear();
    open.fill (false);
    wasPlaying = false;
    overflowed = false;
    expectedBeat = 0.0;
}

void RegionReader::begin (int64_t tick) noexcept
{
    if (played.size() < maxStretches)
        played.push_back ({ tick, tick });
    else
        overflowed = true;
}

void RegionReader::closeAll (int64_t tick) noexcept
{
    for (int p = 0; p < 128; ++p)
    {
        if (! open[static_cast<size_t> (p)])
            continue;
        open[static_cast<size_t> (p)] = false;
        if (heard.size() < maxNotes)
            heard.push_back ({ openStart[static_cast<size_t> (p)], tick, p, openVelocity[static_cast<size_t> (p)], true });
        else
            overflowed = true;
    }
}

void RegionReader::note (int64_t tick, int pitch, int velocity, bool on) noexcept
{
    const auto p = static_cast<size_t> (pitch);
    if (open[p])
    {
        // An off, or the same key struck again: either way the sounding note ends here
        open[p] = false;
        if (heard.size() < maxNotes)
            heard.push_back ({ openStart[p], tick, pitch, openVelocity[p], false });
        else
            overflowed = true;
    }
    if (on)
    {
        open[p] = true;
        openStart[p] = tick;
        openVelocity[p] = velocity;
    }
}

void RegionReader::stop() noexcept
{
    if (wasPlaying && ! played.empty())
        closeAll (played.back().to);
    wasPlaying = false;
}

void RegionReader::process (const Position& position, int numSamples, double sampleRate, const juce::MidiBuffer& in,
                            int ppq) noexcept
{
    if (! position.valid || ! position.playing || numSamples <= 0 || sampleRate <= 0.0 || position.bpm <= 0.0)
    {
        stop();
        return;
    }
    const double beatsPerSample = position.bpm / 60.0 / sampleRate;
    const double start = position.ppq;
    auto tickOf = [ppq] (double beat) { return static_cast<int64_t> (std::llround (beat * ppq)); };

    if (! wasPlaying || std::abs (start - expectedBeat) > 2.0 / ppq)
    {
        // Playback began, or the playhead jumped: what was sounding was cut where we were
        if (wasPlaying && ! played.empty())
            closeAll (played.back().to);
        begin (tickOf (start));
    }
    wasPlaying = true;

    // A cycle that turns inside this block: events after the turn belong at its start
    const bool cycles = position.looping && position.loopEnd > position.loopStart && start < position.loopEnd
                        && start + numSamples * beatsPerSample > position.loopEnd;
    const int split = cycles ? static_cast<int> (std::ceil ((position.loopEnd - start) / beatsPerSample)) : numSamples;
    const bool turns = cycles && split < numSamples;

    bool turned = false;
    for (const auto meta : in)
    {
        const auto message = meta.getMessage();
        if (! message.isNoteOnOrOff())
            continue;
        double beat = start + meta.samplePosition * beatsPerSample;
        if (turns && meta.samplePosition >= split)
        {
            if (! turned)
            {
                if (! played.empty())
                    played.back().to = tickOf (position.loopEnd);
                closeAll (tickOf (position.loopEnd));
                begin (tickOf (position.loopStart));
                turned = true;
            }
            beat = position.loopStart + (meta.samplePosition - split) * beatsPerSample;
        }
        note (tickOf (beat), message.getNoteNumber(), message.getVelocity(), message.isNoteOn());
    }

    if (turns)
    {
        if (! turned)
        {
            if (! played.empty())
                played.back().to = tickOf (position.loopEnd);
            closeAll (tickOf (position.loopEnd));
            begin (tickOf (position.loopStart));
        }
        expectedBeat = position.loopStart + (numSamples - split) * beatsPerSample;
    }
    else
    {
        expectedBeat = start + numSamples * beatsPerSample;
    }
    if (! played.empty())
        played.back().to = tickOf (expectedBeat);
}

} // namespace pulang
