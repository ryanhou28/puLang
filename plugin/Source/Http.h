#pragma once

#include <juce_core/juce_core.h>

namespace pulang
{

// One HTTP GET against `pulang serve`, over a plain socket. Plain HTTP to 127.0.0.1 is
// all it needs, and a socket keeps it clear of the host app's URL loading policies.
struct HttpResult
{
    bool ok = false;
    int status = 0;
    juce::String body;
    juce::String error;
};

HttpResult httpGet (const juce::String& server, const juce::String& path, int timeoutMs,
                    const juce::Thread* thread = nullptr);

HttpResult httpPost (const juce::String& server, const juce::String& path, const juce::String& json, int timeoutMs,
                     const juce::Thread* thread = nullptr);

} // namespace pulang
