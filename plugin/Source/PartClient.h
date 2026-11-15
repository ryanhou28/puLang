#pragma once

#include "Http.h"

#include <juce_core/juce_core.h>

namespace pulang
{

class PulangLiveProcessor;

// Keeps a plugin's part current: polls the song's stamp a few times a second and fetches
// the part again when the song, its overrides or the chosen part change.
class PartClient : public juce::Thread
{
public:
    explicit PartClient (PulangLiveProcessor& owner);
    ~PartClient() override;

    void run() override;

private:
    PulangLiveProcessor& processor;
};

} // namespace pulang
