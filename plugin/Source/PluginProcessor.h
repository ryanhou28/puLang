#pragma once

#include "PartClient.h"
#include "PartExchange.h"
#include "Player.h"
#include "RegionReader.h"

#include <juce_audio_processors/juce_audio_processors.h>

#include <atomic>

namespace pulang
{

// puLang Live: a MIDI effect that plays one part of a puLang song from the host's
// playhead. The song lives in `pulang serve`; the host's instrument makes the sound.
class PulangLiveProcessor : public juce::AudioProcessor
{
public:
    static constexpr const char* defaultServer = "http://127.0.0.1:8950";

    PulangLiveProcessor();
    ~PulangLiveProcessor() override;

    void prepareToPlay (double sampleRate, int maximumBlockSize) override;
    void releaseResources() override {}
    bool isBusesLayoutSupported (const BusesLayout&) const override { return true; }
    void processBlock (juce::AudioBuffer<float>&, juce::MidiBuffer&) override;
    using AudioProcessor::processBlock;

    juce::AudioProcessorEditor* createEditor() override;
    bool hasEditor() const override { return true; }

    const juce::String getName() const override { return JucePlugin_Name; }
    bool acceptsMidi() const override { return true; }
    bool producesMidi() const override { return true; }
    bool isMidiEffect() const override { return true; }
    double getTailLengthSeconds() const override { return 0.0; }

    int getNumPrograms() override { return 1; }
    int getCurrentProgram() override { return 0; }
    void setCurrentProgram (int) override {}
    const juce::String getProgramName (int) override { return {}; }
    void changeProgramName (int, const juce::String&) override {}

    void getStateInformation (juce::MemoryBlock&) override;
    void setStateInformation (const void* data, int sizeInBytes) override;
    void updateTrackProperties (const TrackProperties&) override;

    // What the editor shows
    struct Status
    {
        juce::String server, chosen, trackName, playingPart, title, error, unreachable;
        juce::StringArray parts;
        int version = 0;
        int notes = 0;
        bool connected = false;
        bool fromCache = false;
        // The compile the part came from, and the one it was printed from
        juce::String build, printedBuild;
        bool printed = false;
        // Reading a printed region back: 0 idle, 1 waiting for playback, 2 reading, 3 sending
        int reading = 0;
        juce::String pullResult;
        bool pullFailed = false;
    };
    Status getStatus() const;
    bool isHostPlaying() const noexcept { return hostPlaying.load(); }
    double hostBeat() const noexcept { return lastBeat.load(); }

    // "" follows the track's name
    void choosePart (const juce::String& name);
    void setServer (const juce::String& url);
    juce::String getServer() const;

    // Printing: the part as it plays now, to hand the DAW as a region. Once printed, the
    // plugin goes quiet and lets the region play, until it is set live again.
    std::shared_ptr<const Part> partToPrint() const;
    void setPrinted (bool isPrinted);

    // Reading edits back: while printed, the next stretch of playback is read from the region
    // and sent to the song when playback stops
    void startReading();
    void cancelReading();

    // For the client thread: the reading to send, once playback has stopped
    bool takeReading (juce::String& json);
    void reportPull (const juce::var& answer, const juce::String& error);

    // For the client thread
    juce::String effectivePart() const;
    void publish (std::unique_ptr<Part> part, const juce::String& name, const juce::String& response);
    void reportResponse (const juce::String& server, const juce::var& response);
    void reportUnreachable (const juce::String& server, const juce::String& error);
    void collectRetired();

private:
    void restoreCached (const juce::String& response);

    Player player;
    PartExchange exchange;
    juce::CriticalSection offerLock;   // offers come from the client thread and from restored state

    mutable juce::CriticalSection lock;
    Status status;
    juce::String cachedResponse;
    std::shared_ptr<const Part> latest;   // a copy of the part last handed to the player
    std::atomic<bool> printed { false };

    enum ReadState { idle = 0, armed = 1, reading = 2, done = 3 };
    RegionReader reader;
    std::atomic<int> readState { idle };

    juce::MidiBuffer generated;
    double sampleRate = 44100.0;
    std::atomic<bool> hostPlaying { false };
    std::atomic<double> lastBeat { 0.0 };

    PartClient client { *this };

    JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR (PulangLiveProcessor)
};

} // namespace pulang
