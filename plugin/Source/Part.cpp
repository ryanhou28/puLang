#include "Part.h"

#include <algorithm>

namespace pulang
{

static int64_t asTick (const juce::var& v) { return static_cast<int64_t> (static_cast<double> (v)); }

static bool laneFor (const juce::String& name, Lane& lane)
{
    if (name == "pitchbend") { lane.kind = LaneKind::pitchBend; return true; }
    if (name == "pressure")  { lane.kind = LaneKind::pressure;  return true; }
    if (name.startsWith ("cc"))
    {
        auto number = name.substring (2).getIntValue();
        if (name.substring (2).containsOnly ("0123456789") && number >= 0 && number < 128)
        {
            lane.kind = LaneKind::controlChange;
            lane.number = number;
            return true;
        }
    }
    return false;
}

std::unique_ptr<Part> partFromResponse (const juce::var& response)
{
    const auto& body = response["part"];
    if (! body.isObject())
        return nullptr;

    auto part = std::make_unique<Part>();
    part->name = response["name"].toString();
    part->ppq = std::max (1, static_cast<int> (response.getProperty ("ppq", 960)));
    part->version = static_cast<int> (response.getProperty ("version", 0));

    if (auto* notes = body["notes"].getArray())
    {
        part->notes.reserve (static_cast<size_t> (notes->size()));
        for (const auto& n : *notes)
        {
            auto* fields = n.getArray();
            if (fields == nullptr || fields->size() < 4)
                continue;
            Note note;
            note.start = asTick ((*fields)[0]);
            note.end = note.start + std::max<int64_t> (1, asTick ((*fields)[1]));
            note.pitch = juce::jlimit (0, 127, static_cast<int> ((*fields)[2]));
            note.velocity = juce::jlimit (1, 127, static_cast<int> ((*fields)[3]));
            part->longest = std::max (part->longest, note.end - note.start);
            part->notes.push_back (note);
        }
        std::stable_sort (part->notes.begin(), part->notes.end(),
                          [] (const Note& a, const Note& b) { return a.start < b.start; });
    }

    if (auto* lanes = body["controllers"].getDynamicObject())
    {
        for (const auto& property : lanes->getProperties())
        {
            Lane lane;
            auto* points = property.value.getArray();
            if (points == nullptr || ! laneFor (property.name.toString(), lane))
                continue;
            for (const auto& p : *points)
                if (auto* pair = p.getArray(); pair != nullptr && pair->size() >= 2)
                    lane.points.push_back ({ asTick ((*pair)[0]),
                                             juce::jlimit (0.0f, 1.0f, static_cast<float> (static_cast<double> ((*pair)[1]))) });
            std::stable_sort (lane.points.begin(), lane.points.end(),
                              [] (const Point& a, const Point& b) { return a.tick < b.tick; });
            if (! lane.points.empty())
                part->lanes.push_back (std::move (lane));
        }
    }
    return part;
}

} // namespace pulang
