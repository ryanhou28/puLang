#include "Http.h"

namespace pulang
{

static HttpResult request (const juce::String& method, const juce::String& server, const juce::String& path,
                           const juce::String& body, int timeoutMs, const juce::Thread* thread)
{
    HttpResult result;
    const juce::URL url (server);
    const auto host = url.getDomain().isEmpty() ? juce::String ("127.0.0.1") : url.getDomain();
    const auto port = url.getPort() > 0 ? url.getPort() : 80;

    juce::StreamingSocket socket;
    if (! socket.connect (host, port, 1500))
    {
        result.error = "can't reach " + host + ":" + juce::String (port);
        return result;
    }

    auto head = method + " " + path + " HTTP/1.0\r\nHost: " + host + "\r\nConnection: close\r\n";
    if (body.isNotEmpty())
        head << "Content-Type: application/json\r\nContent-Length: " << juce::String (static_cast<int> (body.getNumBytesAsUTF8())) << "\r\n";
    const auto text = head + "\r\n" + body;
    if (socket.write (text.toRawUTF8(), static_cast<int> (text.getNumBytesAsUTF8())) < 0)
    {
        result.error = "the request could not be sent";
        return result;
    }

    juce::MemoryOutputStream data;
    char buffer[16384];
    const auto deadline = juce::Time::getMillisecondCounter() + static_cast<juce::uint32> (timeoutMs);
    for (;;)
    {
        if (thread != nullptr && thread->threadShouldExit())
            return result;
        const auto ready = socket.waitUntilReady (true, 100);
        if (ready < 0)
            break;
        if (ready == 0)
        {
            if (juce::Time::getMillisecondCounter() > deadline)
            {
                result.error = "no answer within " + juce::String (timeoutMs / 1000) + " s";
                return result;
            }
            continue;
        }
        const auto read = socket.read (buffer, static_cast<int> (sizeof (buffer)), false);
        if (read <= 0)
            break;
        data.write (buffer, static_cast<size_t> (read));
    }

    const auto answer = data.toUTF8();
    const auto split = answer.indexOf ("\r\n\r\n");
    if (split < 0)
    {
        result.error = "an answer that is not HTTP";
        return result;
    }
    result.status = answer.upToFirstOccurrenceOf ("\r\n", false, false).fromFirstOccurrenceOf (" ", false, false).getIntValue();
    result.body = answer.substring (split + 4);
    result.ok = result.status == 200;
    if (! result.ok)
        result.error = "HTTP " + juce::String (result.status);
    return result;
}

HttpResult httpGet (const juce::String& server, const juce::String& path, int timeoutMs, const juce::Thread* thread)
{
    return request ("GET", server, path, {}, timeoutMs, thread);
}

HttpResult httpPost (const juce::String& server, const juce::String& path, const juce::String& json, int timeoutMs,
                     const juce::Thread* thread)
{
    return request ("POST", server, path, json, timeoutMs, thread);
}

} // namespace pulang
