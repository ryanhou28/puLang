#include "PartClient.h"

#include "PluginProcessor.h"

namespace pulang
{

PartClient::PartClient (PulangLiveProcessor& owner) : juce::Thread ("puLang part client"), processor (owner) {}

PartClient::~PartClient() { stopThread (4000); }

void PartClient::run()
{
    juce::String lastStamp, lastName, lastServer;
    juce::String lastBuild;   // which compile the part came from, even across servers

    while (! threadShouldExit())
    {
        processor.collectRetired();
        const auto server = processor.getServer();

        // A region read back while printed goes to the song first
        juce::String reading;
        if (processor.takeReading (reading))
        {
            const auto answer = httpPost (server, "/live/pull", reading, 120000, this);
            if (threadShouldExit())
                break;
            processor.reportPull (answer.ok || answer.status == 500 ? juce::JSON::parse (answer.body) : juce::var(),
                                  answer.ok || answer.status == 500 ? juce::String() : answer.error);
        }

        const auto name = processor.effectivePart();

        const auto stamp = httpGet (server, "/live/stamp", 2000, this);
        if (threadShouldExit())
            break;
        if (! stamp.ok)
        {
            processor.reportUnreachable (server, stamp.error);
            lastStamp = {};
            wait (1000);
            continue;
        }

        const auto now = juce::JSON::parse (stamp.body)["stamp"].toString();
        if (now != lastStamp || name != lastName || server != lastServer)
        {
            // The first request after a change compiles the song, which takes a moment
            const auto answer = httpGet (server, "/live/part?name=" + juce::URL::addEscapeChars (name, true), 120000, this);
            if (threadShouldExit())
                break;
            if (answer.ok)
            {
                const auto response = juce::JSON::parse (answer.body);
                processor.reportResponse (server, response);
                const auto build = response["build"].toString();
                if (build != lastBuild || name != lastName || server != lastServer)
                {
                    processor.publish (partFromResponse (response), name, answer.body);
                    lastBuild = build;
                    lastName = name;
                    lastServer = server;
                }
                lastStamp = now;
            }
            else
            {
                processor.reportUnreachable (server, answer.error);
            }
        }
        wait (250);
    }
}

} // namespace pulang
