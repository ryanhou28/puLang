"""
Listening state: what a player is doing with a song, kept apart from the song.

A song says where its music is: sections, their bars, rehearsal marks, phrases. It
never says "I'm looping bars 1-5 right now", what is soloed, or which sound a part
plays in a sketch. Those belong to whoever is listening, so they live here, beside
the song in its `.pulang` folder and never in its source:

- `session.json`: the loop, where play starts, solo and mute, where an edit lands
  while the song plays. Local, so git ignores it.
- `sketch.json`: which sketch sound each part plays in the browser player, when the
  default for its role is not wanted. A binding for one player, which a song can keep.

The hub (`pulang serve`) holds one session per song. The player making sound keeps
time and obeys it; anything else (the viewer, `pulang play` in a terminal) changes it
through the hub. Ranges are named the way the song names its places:

    5-8           bars 5 to 8 of the song
    25            bar 25 (to loop, the bar alone; to play from, from there on)
    drop          the first time the section `drop` is played
    drop#2        the second time
    drop:hook     the mark `hook` in drop (its first time)
    drop#2:hook   the mark in the second
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

# Where an edit to a playing song lands: the next bar, the next phrase, the next pass
# of the loop (or the next section when nothing loops), or at once
SWAPS = ("bar", "phrase", "loop", "now")

# Sounds the browser's sketch player has (pypulang/web/sketch.js)
SKETCH_SOUNDS = (
    "keys",
    "pad",
    "pluck",
    "organ",
    "bell",
    "brass",
    "strings",
    "lead",
    "bass",
    "sub",
    "drums",
    "off",
)


class Session:
    """One song's listening state, shared by everyone that plays or shows it."""

    def __init__(self, directory: Path):
        self.directory = directory
        self._lock = threading.Lock()
        saved = self._read("session.json")
        self.state: dict[str, Any] = {
            "rev": 0,
            "by": "",
            "playing": False,
            "at": 0,
            "cue": 0,
            "until": None,
            "loop": saved.get("loop"),
            "swap": saved.get("swap") if saved.get("swap") in SWAPS else "bar",
            "mute": list(saved.get("mute") or []),
            "solo": list(saved.get("solo") or []),
            "follow": bool(saved.get("follow", True)),
        }
        if isinstance(saved.get("at"), int):
            self.state["at"] = saved["at"]

    def _read(self, name: str) -> dict[str, Any]:
        path = self.directory / name
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, data: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / name
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        temporary.replace(path)

    def get(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.state)

    def update(self, changes: dict[str, Any], by: str = "") -> dict[str, Any]:
        """
        Change some fields; the rest stay. `cue: true` asks the clock to (re)start at
        `at`, so asking twice to play from bar 25 plays from it twice; `until` is a tick
        to stop at, for playing a stretch once, and lasts until the next cue.
        """
        with self._lock:
            state = self.state
            if "loop" in changes:
                loop = changes["loop"]
                if loop is None or loop is False:
                    state["loop"] = None
                else:
                    start, end = int(loop[0]), int(loop[1])
                    if end <= start:
                        raise ValueError("A loop ends after it starts")
                    state["loop"] = [start, end]
            if "at" in changes and changes["at"] is not None:
                state["at"] = max(0, int(changes["at"]))
            if "playing" in changes:
                state["playing"] = bool(changes["playing"])
            if changes.get("cue"):
                state["cue"] += 1
                state["until"] = None
            if changes.get("until") is not None:
                state["until"] = int(changes["until"])
            if "swap" in changes:
                if changes["swap"] not in SWAPS:
                    raise ValueError(f"swap is one of {', '.join(SWAPS)}")
                state["swap"] = changes["swap"]
            for field in ("mute", "solo"):
                if field in changes:
                    state[field] = sorted({str(n) for n in changes[field] or []})
            if "follow" in changes:
                state["follow"] = bool(changes["follow"])
            state["rev"] += 1
            state["by"] = by
            kept = {k: state[k] for k in ("loop", "at", "swap", "mute", "solo", "follow")}
            try:
                self._write("session.json", kept)
            except OSError:
                pass  # a read-only folder still plays; it just won't reopen where it was
            return dict(state)

    # -- the sketch player's sounds -----------------------------------------------------

    def sketch(self) -> dict[str, str]:
        """Each part's sketch sound, where one was chosen; the rest go by role."""
        parts = self._read("sketch.json").get("parts") or {}
        return {str(k): str(v) for k, v in parts.items() if v in SKETCH_SOUNDS}

    def set_sketch(self, part: str, sound: str | None) -> dict[str, str]:
        with self._lock:
            parts = self.sketch()
            if sound in (None, "", "default"):
                parts.pop(part, None)
            elif sound in SKETCH_SOUNDS:
                parts[part] = sound
            else:
                raise ValueError(f"no sketch sound {sound!r}: {', '.join(SKETCH_SOUNDS)}")
            self._write("sketch.json", {"parts": parts})
            self.state["rev"] += 1
            return parts


# -- naming a stretch of the song ---------------------------------------------------------

_BARS = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$")


def _occurrence(song: dict[str, Any], name: str) -> dict[str, Any]:
    form = song["form"]
    for entry in form:
        if entry["tag"] == name:
            return entry
    section, _, number = name.partition("#")
    matches = [e for e in form if e["section"] == section]
    if not matches:
        names = sorted({e["section"] for e in form})
        raise ValueError(f"no section {section!r}: the song has {', '.join(names)}")
    index = int(number) - 1 if number.isdigit() else 0
    if not 0 <= index < len(matches):
        raise ValueError(f"{section} is played {len(matches)} time(s), not {number}")
    return matches[index]


def bar_span(song: dict[str, Any], first: int, last: int) -> tuple[int, int]:
    """Ticks from the start of bar `first` to the end of bar `last`, counted from 1."""
    bars = song["bars"]
    if not 1 <= first <= last <= len(bars):
        raise ValueError(f"bars {first} to {last}: the song has bars 1 to {len(bars)}")
    end = bars[last] if last < len(bars) else song["end"]
    return bars[first - 1], end


def resolve(spec: str, song: dict[str, Any]) -> tuple[int, int]:
    """
    A stretch of the song named as the module docstring says, as (start, end) ticks.

    `song` is the contract `pulang serve` serves at /live/song (see `pypulang.live`).
    """
    spec = spec.strip()
    bars = _BARS.match(spec)
    if bars:
        first = int(bars.group(1))
        last = int(bars.group(2) or first)
        return bar_span(song, first, last)
    where, _, mark = spec.partition(":")
    entry = _occurrence(song, where)
    if not mark:
        return entry["start"], entry["end"]
    for m in entry.get("marks", []):
        if m["name"] == mark:
            return m["from"], m["to"]
    names = [m["name"] for m in entry.get("marks", [])]
    raise ValueError(
        f"{entry['tag']} has no mark {mark!r}"
        + (f": it has {', '.join(names)}" if names else ": it has none")
    )


def bar_of(song: dict[str, Any], tick: int) -> int:
    """The bar, counted from 1, that holds a tick."""
    bars = song["bars"]
    number = 1
    for index, start in enumerate(bars):
        if start <= tick:
            number = index + 1
    return number


def describe(song: dict[str, Any], start: int, end: int) -> str:
    """A stretch in bars, as a person would say it: "bars 5-8"."""
    first = bar_of(song, start)
    last = bar_of(song, max(start, end - 1))
    return f"bar {first}" if first == last else f"bars {first}-{last}"


def directory_of(song_path: str | Path) -> Path:
    """The song's `.pulang` folder, where its overrides, session and sketch live."""
    path = Path(song_path)
    return path.with_name(path.stem + ".pulang")
