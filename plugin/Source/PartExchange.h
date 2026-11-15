#pragma once

#include "Part.h"

#include <atomic>

namespace pulang
{

// Hands a new part to the audio thread without a lock, and the old one back to be freed.
//
// One slot carries a part toward the audio thread and one carries the replaced part
// away from it. The audio thread swaps only when the way back is clear, so it never
// frees memory; a producer frees what comes back, and a part it offered that was never
// taken. Offer from one thread at a time.
class PartExchange
{
public:
    ~PartExchange()
    {
        delete pending.exchange (nullptr);
        delete retired.exchange (nullptr);
        delete live;
    }

    // Producer side
    void offer (std::unique_ptr<Part> part)
    {
        collect();
        delete pending.exchange (part.release());
    }

    void collect() { delete retired.exchange (nullptr); }

    // Audio side: the new part if one is waiting and the old one could be handed back
    const Part* take() noexcept
    {
        if (retired.load (std::memory_order_acquire) != nullptr)
            return nullptr;
        Part* fresh = pending.exchange (nullptr, std::memory_order_acq_rel);
        if (fresh == nullptr)
            return nullptr;
        retired.store (live, std::memory_order_release);
        live = fresh;
        return live;
    }

private:
    std::atomic<Part*> pending { nullptr };
    std::atomic<Part*> retired { nullptr };
    Part* live = nullptr;   // the audio thread's
};

} // namespace pulang
