// Loads the installed puLang Live Audio Unit the way a DAW does, plays it from a simulated
// transport, and checks what it plays against what `pulang serve` says the part is.
//
//   pulang-host-check --part bass [--song song.py --from 'old text' --to 'new text']
//
// against `pulang serve` on its default port, 8950.
//
// With --song, it also edits the song file, times how long the plugin takes to play the
// new version, and puts the file back.

#include "../Source/Http.h"
#include "../Source/Part.h"

#include <juce_audio_processors/juce_audio_processors.h>
#include <juce_events/juce_events.h>

#include <cstdio>
#include <map>
#include <optional>

using namespace pulang;

namespace
{

constexpr double sampleRate = 48000.0;
// JUCE's AU host drops the sample offsets of an Audio Unit's MIDI output and reports each
// block's events at its start (the plugin sends them; Logic reads them). Small blocks keep
// that error to 1.3 ticks at 120 bpm, so a note heard within 2 ticks of where the server
// put it is a match. The player's own timing, to the sample, is in tests/PlayerTests.cpp.
constexpr int blockSize = 32;
constexpr int64_t tickTolerance = 2;

struct Head : juce::AudioPlayHead
{
    juce::AudioPlayHead::PositionInfo info;
    juce::Optional<PositionInfo> getPosition() const override { return info; }
};

struct Played
{
    int64_t tick;
    int pitch;
    int velocity;
};

juce::String argument (const juce::StringArray& args, const juce::String& name, const juce::String& fallback = {})
{
    const auto i = args.indexOf (name);
    return i >= 0 && i + 1 < args.size() ? args[i + 1] : fallback;
}

std::unique_ptr<juce::AudioPluginInstance> loadPlugin (juce::String& error)
{
    auto format = std::make_unique<juce::AudioUnitPluginFormat>();
    juce::OwnedArray<juce::PluginDescription> found;
    format->findAllTypesForFile (found, "AudioUnit:MidiEffects/aumi,Plv1,Pulg");
    if (found.isEmpty())
    {
        error = "puLang Live (aumi Plv1 Pulg) is not installed";
        return nullptr;
    }
    return format->createInstanceFromDescription (*found[0], sampleRate, blockSize, error);
}

// Play from `fromBeat` to `toBeat`, optionally cycling, and return the note-ons heard
std::vector<Played> run (juce::AudioPluginInstance& plugin, Head& head, double fromBeat, double toBeat,
                         int ppq, std::optional<std::pair<double, double>> loop = {}, int* offs = nullptr,
                         int* balance = nullptr)
{
    std::vector<Played> played;
    juce::AudioBuffer<float> audio (std::max (2, plugin.getTotalNumOutputChannels()), blockSize);
    juce::MidiBuffer midi;
    const double beatsPerSample = 120.0 / 60.0 / sampleRate;
    double beat = fromBeat;
    double travelled = 0.0;
    const double distance = toBeat - fromBeat;
    std::map<int, int> open;

    while (travelled < distance)
    {
        head.info.setIsPlaying (true);
        head.info.setBpm (120.0);
        head.info.setPpqPosition (beat);
        head.info.setTimeInSamples (static_cast<int64_t> (beat / beatsPerSample));
        head.info.setIsLooping (loop.has_value());
        if (loop)
            head.info.setLoopPoints (juce::AudioPlayHead::LoopPoints { loop->first, loop->second });
        midi.clear();
        plugin.processBlock (audio, midi);
        for (const auto meta : midi)
        {
            const auto m = meta.getMessage();
            const double at = beat + meta.samplePosition * beatsPerSample;
            double wrapped = at;
            if (loop && wrapped >= loop->second)
                wrapped = loop->first + (wrapped - loop->second);
            if (m.isNoteOn())
            {
                played.push_back ({ static_cast<int64_t> (std::llround (wrapped * ppq)), m.getNoteNumber(), m.getVelocity() });
                ++open[m.getNoteNumber()];
            }
            else if (m.isNoteOff())
            {
                if (offs != nullptr)
                    ++*offs;
                --open[m.getNoteNumber()];
            }
        }
        beat += blockSize * beatsPerSample;
        travelled += blockSize * beatsPerSample;
        if (loop && beat >= loop->second)
            beat = loop->first + (beat - loop->second);
    }

    // Stop, and count what was left sounding
    head.info.setIsPlaying (false);
    midi.clear();
    plugin.processBlock (audio, midi);
    for (const auto meta : midi)
        if (meta.getMessage().isNoteOff())
            --open[meta.getMessage().getNoteNumber()];
    if (balance != nullptr)
    {
        *balance = 0;
        for (const auto& [pitch, n] : open)
            *balance += std::abs (n);
    }
    return played;
}

struct Expected
{
    int version = 0;
    int ppq = 960;
    std::vector<Note> notes;
    juce::String error;
};

Expected fetch (const juce::String& server, const juce::String& name)
{
    Expected expected;
    const auto answer = httpGet (server, "/live/part?name=" + juce::URL::addEscapeChars (name, true), 120000);
    if (! answer.ok)
    {
        expected.error = answer.error;
        return expected;
    }
    const auto response = juce::JSON::parse (answer.body);
    expected.version = static_cast<int> (response.getProperty ("version", 0));
    if (auto part = partFromResponse (response))
    {
        expected.ppq = part->ppq;
        expected.notes = part->notes;
    }
    else
    {
        expected.error = "the server has no part named " + name;
    }
    return expected;
}

// How many of the notes expected to start in [from, to) were heard, at the right tick
int matches (const std::vector<Played>& played, const Expected& expected, double fromBeat, double toBeat)
{
    std::multimap<std::pair<int64_t, int>, int> heard;
    for (const auto& p : played)
        heard.insert ({ { p.tick, p.pitch }, p.velocity });
    int found = 0;
    for (const auto& n : expected.notes)
    {
        if (n.start < fromBeat * expected.ppq || n.start >= toBeat * expected.ppq)
            continue;
        bool hit = false;
        for (int64_t d = -tickTolerance; d <= tickTolerance && ! hit; ++d)
        {
            auto it = heard.find ({ n.start + d, n.pitch });
            if (it != heard.end() && it->second == n.velocity)
            {
                heard.erase (it);
                hit = true;
            }
        }
        found += hit ? 1 : 0;
    }
    return found;
}

int expectedIn (const Expected& expected, double fromBeat, double toBeat)
{
    int count = 0;
    for (const auto& n : expected.notes)
        count += (n.start >= fromBeat * expected.ppq && n.start < toBeat * expected.ppq) ? 1 : 0;
    return count;
}

// Play the first bars again and again until they match the server's part, or time out
bool waitForPart (juce::AudioPluginInstance& plugin, Head& head, const Expected& expected, double from, double to,
                  double timeoutSeconds, double& took)
{
    const auto started = juce::Time::getMillisecondCounterHiRes();
    const int want = expectedIn (expected, from, to);
    while ((juce::Time::getMillisecondCounterHiRes() - started) / 1000.0 < timeoutSeconds)
    {
        const auto played = run (plugin, head, from, to, expected.ppq);
        if (want > 0 && matches (played, expected, from, to) == want && static_cast<int> (played.size()) >= want)
        {
            took = (juce::Time::getMillisecondCounterHiRes() - started) / 1000.0;
            return true;
        }
        juce::Thread::sleep (100);
    }
    return false;
}

int fail (const juce::String& message)
{
    std::printf ("FAIL %s\n", message.toRawUTF8());
    return 1;
}

} // namespace

int main (int argc, char* argv[])
{
    juce::ScopedJuceInitialiser_GUI gui;
    juce::StringArray args;
    for (int i = 1; i < argc; ++i)
        args.add (argv[i]);

    // The plugin's default server: a hosted Audio Unit's state is the host's own format, so
    // the check names the track, as Logic does, and leaves the server as a new plugin has it
    const juce::String server ("http://127.0.0.1:8950");
    const auto name = argument (args, "--part");
    if (name.isEmpty())
        return fail ("--part is required");

    juce::String error;
    auto plugin = loadPlugin (error);
    if (plugin == nullptr)
        return fail ("could not load the plugin: " + error);
    std::printf ("loaded %s (%s), MIDI effect: %s, buses in/out: %d/%d\n", plugin->getName().toRawUTF8(),
                 plugin->getPluginDescription().pluginFormatName.toRawUTF8(), plugin->isMidiEffect() ? "yes" : "no",
                 plugin->getBusCount (true), plugin->getBusCount (false));

    Head head;
    plugin->setPlayHead (&head);
    plugin->prepareToPlay (sampleRate, blockSize);

    // Name the track as Logic does (an Audio Unit's context name); the plugin follows it
    juce::AudioProcessor::TrackProperties track;
    track.name = name;
    plugin->updateTrackProperties (track);

    auto expected = fetch (server, name);
    if (expected.error.isNotEmpty())
        return fail (expected.error);
    if (expected.notes.empty())
        return fail ("the part has no notes");
    const double songEnd = static_cast<double> (expected.notes.back().end) / expected.ppq;
    // Where the part first plays, a bar early, and 8 beats from there
    const double first = std::max (0.0, std::floor (static_cast<double> (expected.notes.front().start) / expected.ppq) - 4.0);
    const double span = std::min (songEnd, first + 64.0);
    const double window = std::min (span, first + 8.0);
    std::printf ("server: part %s, %zu notes, compile %d\n", name.toRawUTF8(), expected.notes.size(), expected.version);

    double took = 0.0;
    if (! waitForPart (*plugin, head, expected, first, window, 20.0, took))
    {
        const auto heard = run (*plugin, head, first, window, expected.ppq);
        std::printf ("heard %zu note-ons in the first bars; the server expects %d\n", heard.size(),
                     expectedIn (expected, first, window));
        for (size_t i = 0; i < std::min<size_t> (heard.size(), 5); ++i)
            std::printf ("  tick %lld pitch %d vel %d\n", static_cast<long long> (heard[i].tick), heard[i].pitch, heard[i].velocity);
        for (size_t i = 0; i < std::min<size_t> (expected.notes.size(), 5); ++i)
            std::printf ("  expected tick %lld pitch %d vel %d\n", static_cast<long long> (expected.notes[i].start),
                         expected.notes[i].pitch, expected.notes[i].velocity);
        return fail ("the plugin never played the part's first bars");
    }
    std::printf ("plugin has the part after %.2f s\n", took);

    int offs = 0, stuck = 0;
    auto played = run (*plugin, head, first, span, expected.ppq, {}, &offs, &stuck);
    const int want = expectedIn (expected, first, span);
    const int got = matches (played, expected, first, span);
    // The last block can run a moment past the end, and catch a note that starts there
    int inside = 0;
    for (const auto& p : played)
    {
        if (p.tick < span * expected.ppq - tickTolerance)
            ++inside;
        else
            std::printf ("  (past the end: tick %lld pitch %d)\n", static_cast<long long> (p.tick), p.pitch);
    }
    std::printf ("straight through beats %.0f-%.0f: %d of %d notes at the right tick, pitch and velocity; "
                 "%d note-ons inside, %d note-offs, %d left sounding\n", first, span, got, want, inside, offs, stuck);
    if (got != want || inside != want || stuck != 0)
        return fail ("straight playback does not match the server");

    // A one-bar cycle in the part's first bars, three times round
    const std::pair<double, double> loop { first + 4.0, first + 8.0 };
    played = run (*plugin, head, loop.first, loop.first + 3 * 4.0, expected.ppq, loop, nullptr, &stuck);
    const int perPass = expectedIn (expected, loop.first, loop.second);
    std::printf ("cycle over beats %.0f-%.0f, three passes: %zu note-ons (at least %d, plus held notes struck again at each pass), %d left sounding\n", loop.first, loop.second, played.size(),
                 3 * perPass, stuck);
    if (static_cast<int> (played.size()) < 3 * perPass || stuck != 0)
        return fail ("the cycle does not repeat the part");

    // Edit the song, and time how long the plugin takes to play the new version
    const auto songPath = argument (args, "--song");
    if (songPath.isNotEmpty())
    {
        const juce::File song (songPath);
        const auto original = song.loadFileAsString();
        const auto from = argument (args, "--from"), to = argument (args, "--to");
        if (! original.contains (from))
            return fail ("--from text is not in the song");
        const auto edited = original.replace (from, to);
        const auto saved = juce::Time::getMillisecondCounterHiRes();
        song.replaceWithText (edited);
        // Ask the server for the new part, which compiles it
        auto next = fetch (server, name);
        const double compiled = (juce::Time::getMillisecondCounterHiRes() - saved) / 1000.0;
        bool ok = next.error.isEmpty() && next.version != expected.version;
        double heard = 0.0;
        if (ok)
            ok = waitForPart (*plugin, head, next, first, window, 20.0, heard);
        const double total = (juce::Time::getMillisecondCounterHiRes() - saved) / 1000.0;
        song.replaceWithText (original);
        if (! ok)
            return fail ("the plugin did not pick up the edited song" + (next.error.isNotEmpty() ? ": " + next.error : juce::String()));
        std::printf ("after saving an edit: compiled in %.2f s, the plugin played the new version %.2f s after the save\n",
                     compiled, total);
    }

    plugin->releaseResources();
    std::printf ("OK\n");
    return 0;
}
