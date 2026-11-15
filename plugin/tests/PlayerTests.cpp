// The player against a simulated host: timing, chasing into held notes, stopping, the
// cycle (whether or not the host splits its block at the cycle's end), a new part arriving
// mid-play, controller lanes, and no stuck notes however the playhead jumps.

#include "../Source/Part.h"
#include "../Source/Player.h"
#include "../Source/PrintMidi.h"
#include "../Source/RegionReader.h"

#include <cstdio>
#include <functional>
#include <map>
#include <random>
#include <vector>

using namespace pulang;

static int failures = 0;
static int checks = 0;

#define CHECK(cond, ...)                                       \
    do {                                                       \
        ++checks;                                              \
        if (! (cond)) {                                        \
            ++failures;                                        \
            std::printf ("FAIL %s:%d: ", __FILE__, __LINE__);  \
            std::printf (__VA_ARGS__);                         \
            std::printf ("\n");                                \
        }                                                      \
    } while (0)

static constexpr double sampleRate = 48000.0;
static constexpr double bpm = 120.0;                         // a beat is 24000 samples
static constexpr double beatsPerSample = bpm / 60.0 / sampleRate;

struct Event
{
    int64_t sample;   // from the start of the run
    int status;       // 0x90, 0x80, 0xE0, ...
    int a, b;
};

static Part makePart (std::vector<Note> notes, std::vector<Lane> lanes = {})
{
    Part part;
    part.ppq = 960;
    part.name = "test";
    for (const auto& n : notes)
        part.longest = std::max (part.longest, n.end - n.start);
    part.notes = std::move (notes);
    part.lanes = std::move (lanes);
    return part;
}

// One block, collected with its position in the run
static void collect (juce::MidiBuffer& buffer, int64_t offset, std::vector<Event>& into)
{
    for (const auto meta : buffer)
    {
        const auto* data = meta.data;
        into.push_back ({ offset + meta.samplePosition, data[0] & 0xf0, data[1], meta.numBytes > 2 ? data[2] : 0 });
    }
    buffer.clear();
}

// A host whose transport runs from `from` beats for `blocks` blocks
static std::vector<Event> play (Player& player, double from, int blocks, int blockSize = 512,
                                std::function<void (Position&)> adjust = {})
{
    std::vector<Event> events;
    juce::MidiBuffer buffer;
    double beat = from;
    for (int i = 0; i < blocks; ++i)
    {
        Position position;
        position.valid = position.playing = true;
        position.ppq = beat;
        position.bpm = bpm;
        if (adjust)
            adjust (position);
        player.process (position, blockSize, sampleRate, buffer);
        collect (buffer, static_cast<int64_t> (i) * blockSize, events);
        beat = position.ppq + blockSize * beatsPerSample;
    }
    return events;
}

static void stop (Player& player, std::vector<Event>& events, int64_t at)
{
    juce::MidiBuffer buffer;
    Position stopped;
    stopped.valid = true;
    stopped.playing = false;
    player.process (stopped, 512, sampleRate, buffer);
    collect (buffer, at, events);
}

static std::vector<Event> only (const std::vector<Event>& events, int status, int pitch = -1)
{
    std::vector<Event> out;
    for (const auto& e : events)
        if (e.status == status && (pitch < 0 || e.a == pitch) && ! (status == 0x90 && e.b == 0))
            out.push_back (e);
    return out;
}

// Every note-on ended by a note-off, in order, per key
static bool balanced (const std::vector<Event>& events)
{
    std::map<int, int> open;
    for (const auto& e : events)
    {
        if (e.status == 0x90 && e.b > 0)
        {
            if (open[e.a] != 0)
                return false;   // a key struck again without its note-off first
            open[e.a] = 1;
        }
        else if (e.status == 0x80)
        {
            open[e.a] = 0;
        }
    }
    for (const auto& [pitch, n] : open)
        if (n != 0)
            return false;
    return true;
}

static void timing()
{
    auto part = makePart ({ { 960, 1440, 60, 90 } });
    Player player;
    player.setPart (&part);
    auto events = play (player, 0.0, 120);
    const auto ons = only (events, 0x90);
    const auto offs = only (events, 0x80);
    CHECK (ons.size() == 1 && ons[0].sample == 24000 && ons[0].a == 60 && ons[0].b == 90,
           "note-on at beat 1 should be at sample 24000 (got %zu ons, first at %lld)", ons.size(),
           ons.empty() ? -1LL : static_cast<long long> (ons[0].sample));
    CHECK (offs.size() == 1 && offs[0].sample == 36000, "note-off at beat 1.5 should be at sample 36000");
}

static void chaseIntoAHeldNote()
{
    auto part = makePart ({ { 960, 1920, 62, 80 } });
    Player player;
    player.setPart (&part);
    auto events = play (player, 1.25, 4);
    const auto ons = only (events, 0x90);
    CHECK (ons.size() == 1 && ons[0].sample == 0 && ons[0].a == 62, "a note under the playhead starts at once");
    stop (player, events, 4 * 512);
    CHECK (only (events, 0x80).size() == 1 && player.sounding() == 0, "stopping ends the sounding note");
    CHECK (balanced (events), "balanced after a stop");
}

static void cycle (bool hostSplits)
{
    // A in the first half beat; B crosses the cycle's end at beat 2
    auto part = makePart ({ { 0, 480, 60, 100 }, { 1440, 2400, 64, 100 } });
    Player player;
    player.setPart (&part);

    std::vector<Event> events;
    juce::MidiBuffer buffer;
    const double loopStart = 0.0, loopEnd = 2.0;
    double beat = 0.0;
    int64_t sample = 0;
    for (int i = 0; i < 400; ++i)
    {
        int size = 512;
        if (hostSplits && beat + size * beatsPerSample > loopEnd)
            size = std::max (1, static_cast<int> (std::lround ((loopEnd - beat) / beatsPerSample)));
        Position position;
        position.valid = position.playing = position.looping = true;
        position.ppq = beat;
        position.bpm = bpm;
        position.loopStart = loopStart;
        position.loopEnd = loopEnd;
        player.process (position, size, sampleRate, buffer);
        collect (buffer, sample, events);
        sample += size;
        beat += size * beatsPerSample;
        if (beat >= loopEnd - 1e-9)
            beat = loopStart + (beat - loopEnd);
    }
    stop (player, events, sample);

    const double passes = sample * beatsPerSample / (loopEnd - loopStart);
    const auto a = only (events, 0x90, 60);
    const auto b = only (events, 0x90, 64);
    CHECK (std::abs (static_cast<double> (a.size()) - std::ceil (passes)) <= 1.0, "A once per pass (%zu for %.1f passes, %s)",
           a.size(), passes, hostSplits ? "host splits" : "player splits");
    CHECK (std::abs (static_cast<double> (b.size()) - std::floor (passes)) <= 1.0, "B once per pass (%zu)", b.size());
    // A starts at every pass, on the cycle's first sample
    bool aligned = true;
    for (size_t i = 1; i < a.size(); ++i)
        aligned &= std::abs ((a[i].sample - a[i - 1].sample) - 48000) <= 1;
    CHECK (aligned, "A repeats every two beats (%s)", hostSplits ? "host splits" : "player splits");
    // B is cut at the cycle's end rather than left sounding into the next pass
    const auto bOffs = only (events, 0x80, 64);
    bool cut = ! bOffs.empty();
    for (size_t i = 0; i + 1 < bOffs.size(); ++i)
        cut &= std::abs ((bOffs[i].sample % 48000)) <= 1 || std::abs ((bOffs[i].sample % 48000) - 48000) <= 1;
    CHECK (cut, "B ends at the cycle's end (%s)", hostSplits ? "host splits" : "player splits");
    CHECK (balanced (events), "balanced through the cycle (%s)", hostSplits ? "host splits" : "player splits");
}

static void aNewPartMidPlay()
{
    auto first = makePart ({ { 0, 9600, 60, 100 } });
    auto second = makePart ({ { 0, 9600, 67, 100 } });
    Player player;
    player.setPart (&first);
    auto events = play (player, 0.0, 10);
    player.setPart (&second);
    const double beat = 10 * 512 * beatsPerSample;
    auto after = play (player, beat, 2);
    CHECK (! after.empty() && after[0].status == 0x80 && after[0].a == 60 && after[0].sample == 0,
           "the old part's note ends first");
    const auto ons = only (after, 0x90);
    CHECK (ons.size() == 1 && ons[0].a == 67 && ons[0].sample == 0, "the new part's held note starts at once");
    for (auto& e : after)
        e.sample += 10 * 512;
    events.insert (events.end(), after.begin(), after.end());
    stop (player, events, 12 * 512);
    CHECK (balanced (events), "balanced across the swap");
}

static void lanes()
{
    Lane bend;
    bend.kind = LaneKind::pitchBend;
    bend.points = { { 960, 1.0f }, { 1440, 0.5f } };
    Lane mod;
    mod.kind = LaneKind::controlChange;
    mod.number = 1;
    mod.points = { { 0, 0.0f }, { 960, 1.0f } };
    auto part = makePart ({ { 0, 1920, 60, 100 } }, { bend, mod });
    Player player;
    player.setPart (&part);
    auto events = play (player, 0.0, 100);

    const auto bends = only (events, 0xE0);
    CHECK (bends.size() == 3, "rest at the start, then two points (got %zu)", bends.size());
    if (bends.size() == 3)
    {
        CHECK (bends[0].sample == 0 && bends[0].a == 0 && bends[0].b == 64, "the bend starts at rest, 8192");
        CHECK (bends[1].sample == 24000 && bends[1].a == 0x7f && bends[1].b == 0x7f, "full bend at beat 1");
        CHECK (bends[2].sample == 36000 && bends[2].b == 64, "back to rest at beat 1.5");
    }
    const auto ccs = only (events, 0xB0);
    CHECK (ccs.size() == 2 && ccs[0].a == 1 && ccs[1].b == 127 && ccs[1].sample == 24000, "CC1 0 then 127 at beat 1");

    // Locating to beat 1.25 sends what each lane holds there
    Player again;
    again.setPart (&part);
    auto chased = play (again, 1.25, 1);
    const auto chasedBends = only (chased, 0xE0);
    const auto chasedCcs = only (chased, 0xB0);
    CHECK (chasedBends.size() == 1 && chasedBends[0].b == 0x7f, "a locate inside a bend sends the bend");
    CHECK (chasedCcs.size() == 1 && chasedCcs[0].b == 127, "a locate after a CC point sends its value");
}

static void theSameKeyOverlapping()
{
    auto part = makePart ({ { 0, 960, 60, 100 }, { 480, 1440, 60, 90 } });
    Player player;
    player.setPart (&part);
    auto events = play (player, 0.0, 120);
    const auto ons = only (events, 0x90, 60);
    const auto offs = only (events, 0x80, 60);
    CHECK (ons.size() == 2 && offs.size() == 2, "two strikes, two releases (%zu, %zu)", ons.size(), offs.size());
    if (offs.size() == 2)
    {
        CHECK (offs[0].sample == 12000 && offs[1].sample == 36000, "the first is ended by the second strike");
    }
    CHECK (balanced (events), "balanced with overlapping strikes");
}

static void noStuckNotesWhateverTheHostDoes()
{
    std::mt19937 random (7);
    std::vector<Note> notes;
    for (int i = 0; i < 2000; ++i)
    {
        const int64_t start = static_cast<int64_t> (random() % (960 * 64));
        const int64_t length = 1 + static_cast<int64_t> (random() % 3840);
        notes.push_back ({ start, start + length, 36 + static_cast<int> (random() % 48), 1 + static_cast<int> (random() % 127) });
    }
    std::sort (notes.begin(), notes.end(), [] (const Note& a, const Note& b) { return a.start < b.start; });
    auto part = makePart (notes);
    Player player;
    player.setPart (&part);

    std::vector<Event> events;
    juce::MidiBuffer buffer;
    double beat = 0.0;
    int64_t sample = 0;
    for (int i = 0; i < 5000; ++i)
    {
        const int size = 32 + static_cast<int> (random() % 1024);
        Position position;
        position.valid = true;
        position.playing = (random() % 50) != 0;
        position.bpm = 60.0 + (random() % 120);
        position.looping = (random() % 3) == 0;
        position.loopStart = 4.0;
        position.loopEnd = 4.0 + 1 + (random() % 8);
        if (random() % 40 == 0)
            beat = (random() % 6400) / 100.0;   // a locate
        position.ppq = beat;
        player.process (position, size, sampleRate, buffer);
        collect (buffer, sample, events);
        sample += size;
        if (position.playing)
            beat += size * position.bpm / 60.0 / sampleRate;
        if (position.looping && beat >= position.loopEnd && position.ppq < position.loopEnd)
            beat = position.loopStart + (beat - position.loopEnd);
    }
    stop (player, events, sample);
    CHECK (player.sounding() == 0, "nothing sounding after a stop");
    CHECK (balanced (events), "every note-on ended, whatever the host does (%zu events)", events.size());
}

static void printing()
{
    // A part that starts on beat 2, with a bend: what the DAW will take as a region
    Lane bend;
    bend.kind = LaneKind::pitchBend;
    bend.points = { { 1200, 1.0f } };
    auto part = makePart ({ { 960, 1440, 60, 90 }, { 1440, 2400, 64, 70 } }, { bend });
    part.name = "lead";

    juce::MemoryOutputStream out;
    CHECK (midiFileFor (part).writeTo (out, 1), "the file writes");
    juce::MemoryInputStream in (out.getData(), out.getDataSize(), false);
    juce::MidiFile file;
    CHECK (file.readFrom (in), "the file reads back");
    CHECK (file.getTimeFormat() == 960 && file.getNumTracks() == 1, "960 ticks a beat, one track");
    if (file.getNumTracks() != 1)
        return;

    const auto& track = *file.getTrack (0);
    juce::String name;
    bool padded = false, bent = false;
    std::vector<std::tuple<int, int, int>> ons, offs;
    for (const auto* e : track)
    {
        const auto& m = e->message;
        const auto at = static_cast<int> (m.getTimeStamp());
        if (m.isTrackNameEvent()) name = m.getTextFromTextMetaEvent();
        if (m.isController() && m.getControllerNumber() == 110 && at == 0) padded = true;
        if (m.isPitchWheel() && at == 1200 && m.getPitchWheelValue() == 16383) bent = true;
        if (m.isNoteOn()) ons.emplace_back (at, m.getNoteNumber(), m.getVelocity());
        if (m.isNoteOff()) offs.emplace_back (at, m.getNoteNumber(), 0);
    }
    CHECK (name == "lead", "the track is named after the part");
    CHECK (padded, "a part that starts late still begins its region at the song's start");
    CHECK (bent, "the bend is in the file, at full scale");
    CHECK (ons == (std::vector<std::tuple<int, int, int>> { { 960, 60, 90 }, { 1440, 64, 70 } }), "notes at their ticks and velocities");
    CHECK (offs.size() == 2 && std::get<0> (offs[0]) == 1440 && std::get<0> (offs[1]) == 2400, "each note ends where it should");

    // A part that starts on the downbeat needs no padding
    auto downbeat = makePart ({ { 0, 480, 60, 90 } });
    bool anyPadding = false;
    const auto downbeatFile = midiFileFor (downbeat);
    for (const auto* e : *downbeatFile.getTrack (0))
        anyPadding |= e->message.isController();
    CHECK (! anyPadding, "no padding when the part starts on the downbeat");
}

// A host playing a region into the reader: each block carries the note-ons and -offs that
// fall in it, at their samples, as Logic sends a region through a MIDI effect
static void readRegion (RegionReader& reader, const std::vector<Note>& region, double from, int blocks,
                        double loopStart = -1.0, double loopEnd = -1.0, int blockSize = 512)
{
    double beat = from;
    for (int i = 0; i < blocks; ++i)
    {
        juce::MidiBuffer in;
        const double end = beat + blockSize * beatsPerSample;
        auto add = [&] (double at0, double at1, double offsetSamples, double origin) {
            for (const auto& n : region)
            {
                const double on = n.start / 960.0, off = n.end / 960.0;
                if (on >= at0 && on < at1)
                    in.addEvent (juce::MidiMessage::noteOn (1, n.pitch, static_cast<juce::uint8> (n.velocity)),
                                 static_cast<int> (std::lround (offsetSamples + (on - origin) / beatsPerSample)));
                if (off >= at0 && off < at1)
                    in.addEvent (juce::MidiMessage::noteOff (1, n.pitch),
                                 static_cast<int> (std::lround (offsetSamples + (off - origin) / beatsPerSample)));
            }
        };
        Position position;
        position.valid = position.playing = true;
        position.ppq = beat;
        position.bpm = bpm;
        double next = end;
        if (loopEnd > loopStart && loopStart >= 0.0)
        {
            position.looping = true;
            position.loopStart = loopStart;
            position.loopEnd = loopEnd;
            if (end > loopEnd)
            {
                const double split = std::ceil ((loopEnd - beat) / beatsPerSample);
                add (beat, loopEnd, 0.0, beat);
                add (loopStart, loopStart + (blockSize - split) * beatsPerSample, split, loopStart);
                next = loopStart + (blockSize - split) * beatsPerSample;
            }
            else
                add (beat, end, 0.0, beat);
        }
        else
            add (beat, end, 0.0, beat);
        reader.process (position, blockSize, sampleRate, in, 960);
        beat = next;
    }
    Position stopped;
    stopped.valid = true;
    reader.process (stopped, blockSize, sampleRate, {}, 960);
}

static void reading()
{
    // A region played straight through: every note on its tick, the stretch from where it began
    const std::vector<Note> region { { 0, 480, 60, 90 }, { 600, 1000, 64, 71 }, { 1920, 3840, 67, 100 } };
    RegionReader reader;
    readRegion (reader, region, 0.0, 200);   // a beat is 24000 samples: past beat 4
    const auto& heard = reader.notes();
    CHECK (heard.size() == 3, "three notes heard (%zu)", heard.size());
    bool exact = heard.size() == 3;
    for (size_t i = 0; exact && i < 3; ++i)
        exact = heard[i].start == region[i].start && heard[i].end == region[i].end && heard[i].pitch == region[i].pitch
                && heard[i].velocity == region[i].velocity && ! heard[i].cut;
    CHECK (exact, "each note at its tick, length and velocity");
    CHECK (reader.stretches().size() == 1 && reader.stretches()[0].from == 0 && reader.stretches()[0].to > 3840,
           "one stretch from the start");

    // Stopping inside a note cuts it there
    RegionReader stopped;
    readRegion (stopped, region, 0.0, 141);   // to beat 3, inside the last note
    const auto& cut = stopped.notes();
    CHECK (cut.size() == 3 && cut.back().pitch == 67 && cut.back().cut && cut.back().end == stopped.stretches()[0].to,
           "the held note is cut where playback stopped");

    // A cycle that turns inside a block: notes after the turn are placed from the cycle's start,
    // and a note still sounding at its end is cut there
    const std::vector<Note> looped { { 0, 240, 60, 90 }, { 1440, 2400, 64, 80 } };
    RegionReader cycling;
    readRegion (cycling, looped, 0.0, 400, 0.0, 2.0);   // four turns
    int firsts = 0;
    bool placed = true, cutAtTurn = false;
    for (const auto& n : cycling.notes())
    {
        if (n.pitch == 60)
        {
            ++firsts;
            placed &= n.start == 0 && n.end == 240;
        }
        if (n.pitch == 64 && n.cut && n.start == 1440 && n.end == 1920)
            cutAtTurn = true;
    }
    CHECK (firsts >= 4 && placed, "the first note heard at tick 0 on every pass (%d passes)", firsts);
    CHECK (cutAtTurn, "the note across the cycle's end is cut at the turn");
    CHECK (cycling.stretches().size() >= 4 && cycling.stretches()[1].from == 0, "each pass is a stretch of its own");
}

int main()
{
    timing();
    chaseIntoAHeldNote();
    cycle (false);
    cycle (true);
    aNewPartMidPlay();
    lanes();
    theSameKeyOverlapping();
    noStuckNotesWhateverTheHostDoes();
    printing();
    reading();

    std::printf ("%d checks, %d failed\n", checks, failures);
    return failures == 0 ? 0 : 1;
}
