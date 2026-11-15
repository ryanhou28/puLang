#include "PluginProcessor.h"

#include "PluginEditor.h"

namespace pulang
{

PulangLiveProcessor::PulangLiveProcessor() : AudioProcessor (BusesProperties()) // a MIDI effect: no audio at all
{
    status.server = defaultServer;
    client.startThread (juce::Thread::Priority::low);
}

PulangLiveProcessor::~PulangLiveProcessor() { client.stopThread (4000); }

void PulangLiveProcessor::prepareToPlay (double newSampleRate, int)
{
    sampleRate = newSampleRate;
    generated.ensureSize (8192);
}

void PulangLiveProcessor::processBlock (juce::AudioBuffer<float>& buffer, juce::MidiBuffer& midi)
{
    if (auto* fresh = exchange.take())
        player.setPart (fresh);

    Position position;
    if (auto* head = getPlayHead())
    {
        if (auto info = head->getPosition())
        {
            if (auto ppq = info->getPpqPosition())
            {
                position.valid = true;
                position.ppq = *ppq;
            }
            position.bpm = info->getBpm().orFallback (120.0);
            position.playing = info->getIsPlaying();
            position.looping = info->getIsLooping();
            if (auto loop = info->getLoopPoints())
            {
                position.loopStart = loop->ppqStart;
                position.loopEnd = loop->ppqEnd;
            }
        }
    }
    hostPlaying.store (position.playing);
    lastBeat.store (position.ppq);

    // Reading a printed region: what comes in is the region playing
    if (printed.load())
    {
        const auto state = readState.load (std::memory_order_acquire);
        if (state == armed || state == reading)
        {
            const auto* part = player.getPart();
            reader.process (position, buffer.getNumSamples(), sampleRate, midi, part != nullptr ? part->ppq : 960);
            if (position.playing && state == armed)
                readState.store (reading, std::memory_order_release);
            else if (! position.playing && state == reading)
                readState.store (done, std::memory_order_release);
        }
    }

    generated.clear();
    if (printed.load())
    {
        // The region printed on the track plays the part now; end anything still sounding
        if (player.sounding() > 0)
            player.stopAll (generated, 0);
    }
    else
    {
        player.process (position, buffer.getNumSamples(), sampleRate, generated);
    }
    // What comes in (a region on the track, a keyboard) still plays, alongside the part
    midi.addEvents (generated, 0, buffer.getNumSamples(), 0);
    buffer.clear();
}

juce::AudioProcessorEditor* PulangLiveProcessor::createEditor() { return new PulangLiveEditor (*this); }

// -----------------------------------------------------------------------------
// State: the chosen part, the server, and the last part played, so a project opened
// without `pulang serve` running still plays what it played when it was saved.

void PulangLiveProcessor::getStateInformation (juce::MemoryBlock& destination)
{
    juce::XmlElement xml ("PulangLive");
    {
        const juce::ScopedLock sl (lock);
        xml.setAttribute ("server", status.server);
        xml.setAttribute ("part", status.chosen);
        xml.setAttribute ("cached", cachedResponse);
        xml.setAttribute ("printed", status.printed);
        xml.setAttribute ("printedBuild", status.printedBuild);
    }
    copyXmlToBinary (xml, destination);
}

void PulangLiveProcessor::setStateInformation (const void* data, int sizeInBytes)
{
    auto xml = getXmlFromBinary (data, sizeInBytes);
    if (xml == nullptr || ! xml->hasTagName ("PulangLive"))
        return;
    {
        const juce::ScopedLock sl (lock);
        status.server = xml->getStringAttribute ("server", defaultServer);
        status.chosen = xml->getStringAttribute ("part");
        status.printed = xml->getBoolAttribute ("printed", false);
        status.printedBuild = xml->getStringAttribute ("printedBuild");
        printed.store (status.printed);
    }
    restoreCached (xml->getStringAttribute ("cached"));
}

void PulangLiveProcessor::restoreCached (const juce::String& response)
{
    if (response.isEmpty())
        return;
    const auto parsed = juce::JSON::parse (response);
    auto part = partFromResponse (parsed);
    if (part == nullptr)
        return;
    {
        const juce::ScopedLock sl (lock);
        status.playingPart = part->name;
        status.notes = static_cast<int> (part->notes.size());
        status.version = part->version;
        status.title = parsed["title"].toString();
        status.build = parsed["build"].toString();
        status.fromCache = true;
        cachedResponse = response;
        latest = std::make_shared<const Part> (*part);
    }
    const juce::ScopedLock sl (offerLock);
    exchange.offer (std::move (part));
}

void PulangLiveProcessor::updateTrackProperties (const TrackProperties& properties)
{
    const juce::ScopedLock sl (lock);
    status.trackName = properties.name;
}

// -----------------------------------------------------------------------------

PulangLiveProcessor::Status PulangLiveProcessor::getStatus() const
{
    const juce::ScopedLock sl (lock);
    auto copy = status;
    copy.reading = readState.load();
    return copy;
}

void PulangLiveProcessor::choosePart (const juce::String& name)
{
    const juce::ScopedLock sl (lock);
    status.chosen = name;
}

void PulangLiveProcessor::setServer (const juce::String& url)
{
    const juce::ScopedLock sl (lock);
    status.server = url.trim().isEmpty() ? juce::String (defaultServer) : url.trim();
}

juce::String PulangLiveProcessor::getServer() const
{
    const juce::ScopedLock sl (lock);
    return status.server;
}

juce::String PulangLiveProcessor::effectivePart() const
{
    const juce::ScopedLock sl (lock);
    if (status.chosen.isNotEmpty())
        return status.chosen;
    // Follow the track's name, matching a part of the song whatever the case
    for (const auto& part : status.parts)
        if (part.equalsIgnoreCase (status.trackName.trim()))
            return part;
    return status.trackName.trim();
}

void PulangLiveProcessor::publish (std::unique_ptr<Part> part, const juce::String& name, const juce::String& response)
{
    if (part == nullptr)
    {
        // No such part: play nothing rather than the part this track had
        part = std::make_unique<Part>();
        part->name = name;
    }
    {
        const juce::ScopedLock sl (lock);
        status.playingPart = part->name;
        status.notes = static_cast<int> (part->notes.size());
        status.version = part->version;
        status.build = juce::JSON::parse (response)["build"].toString();
        status.fromCache = false;
        if (! part->notes.empty() || ! part->lanes.empty())
            cachedResponse = response;
        latest = std::make_shared<const Part> (*part);
    }
    const juce::ScopedLock sl (offerLock);
    exchange.offer (std::move (part));
}

std::shared_ptr<const Part> PulangLiveProcessor::partToPrint() const
{
    const juce::ScopedLock sl (lock);
    return latest;
}

void PulangLiveProcessor::setPrinted (bool isPrinted)
{
    const juce::ScopedLock sl (lock);
    status.printed = isPrinted;
    status.printedBuild = isPrinted ? status.build : juce::String();
    status.pullResult = {};
    printed.store (isPrinted);
    if (! isPrinted)
        readState.store (idle);
}

void PulangLiveProcessor::startReading()
{
    if (! printed.load())
        return;
    const auto state = readState.load (std::memory_order_acquire);
    if (state != idle && state != done)
        return;
    reader.reset();   // the audio thread leaves the reader alone while idle
    {
        const juce::ScopedLock sl (lock);
        status.pullResult = {};
        status.pullFailed = false;
    }
    readState.store (armed, std::memory_order_release);
}

void PulangLiveProcessor::cancelReading()
{
    auto expected = static_cast<int> (armed);
    readState.compare_exchange_strong (expected, idle);
}

bool PulangLiveProcessor::takeReading (juce::String& json)
{
    if (readState.load (std::memory_order_acquire) != done)
        return false;

    juce::Array<juce::var> notes, covered;
    for (const auto& n : reader.notes())
        notes.add (juce::Array<juce::var> { juce::var (static_cast<juce::int64> (n.start)),
                                            juce::var (static_cast<juce::int64> (n.end - n.start)), n.pitch, n.velocity,
                                            n.cut });
    for (const auto& r : reader.stretches())
        if (r.to > r.from)
            covered.add (juce::Array<juce::var> { juce::var (static_cast<juce::int64> (r.from)),
                                                  juce::var (static_cast<juce::int64> (r.to)) });

    auto body = std::make_unique<juce::DynamicObject>();
    {
        const juce::ScopedLock sl (lock);
        body->setProperty ("name", status.playingPart);
        body->setProperty ("printedBuild", status.printedBuild);
        body->setProperty ("ppq", latest != nullptr ? latest->ppq : 960);
    }
    body->setProperty ("notes", notes);
    body->setProperty ("covered", covered);
    body->setProperty ("full", reader.full());
    json = juce::JSON::toString (juce::var (body.release()), true);
    readState.store (idle, std::memory_order_release);
    return true;
}

void PulangLiveProcessor::reportPull (const juce::var& answer, const juce::String& error)
{
    const juce::ScopedLock sl (lock);
    if (error.isNotEmpty() || ! static_cast<bool> (answer.getProperty ("ok", false)))
    {
        status.pullFailed = true;
        status.pullResult = error.isNotEmpty() ? error : answer["error"].toString();
        return;
    }
    status.pullFailed = false;
    status.pullResult = answer["summary"].toString();
    // The region and the song agree again: the song now has the region's edits
    status.printedBuild = answer["build"].toString();
}

void PulangLiveProcessor::reportResponse (const juce::String& server, const juce::var& response)
{
    const juce::ScopedLock sl (lock);
    if (server != status.server)
        return;
    status.connected = true;
    status.unreachable = {};
    status.title = response["title"].toString();
    status.error = response["error"].isString() ? response["error"].toString() : juce::String();
    status.parts.clear();
    if (auto* parts = response["parts"].getArray())
        for (const auto& p : *parts)
            status.parts.add (p.toString());
}

void PulangLiveProcessor::reportUnreachable (const juce::String& server, const juce::String& error)
{
    const juce::ScopedLock sl (lock);
    if (server != status.server)
        return;
    status.connected = false;
    status.unreachable = error;
}

void PulangLiveProcessor::collectRetired()
{
    const juce::ScopedLock sl (offerLock);
    exchange.collect();
}

} // namespace pulang

juce::AudioProcessor* JUCE_CALLTYPE createPluginFilter() { return new pulang::PulangLiveProcessor(); }
