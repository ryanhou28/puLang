"""
The song as players play it: each part's notes and controller lanes in ticks from the
start of the song, the time they are played in, and where the song's places are.

This is the contract every projection reads (docs/projections.md). A puLang plugin
sits on a DAW track (in Logic, the MIDI FX slot above the instrument), asks
`pulang serve` for its part, and plays it from the host's playhead. The browser's
sketch player reads the whole song. The players own the sound, the mix and the
transport; the song owns the notes. Nothing is pushed into a player: it asks again
when the song or its overrides change, so saving the song file is all it takes to
hear the change.

Each compile is compared with the one before, part by part and bar by bar, so a
player is told what changed ("lead, bars 33-40") and can swap just that in at the
next bar or phrase without stopping. `pulang serve` watches the files and compiles
as soon as one is saved; a player waiting on /live/watch hears of it at once.

A compile that fails keeps the last one that worked, with the error beside it, so a
typo in the song never silences a playing loop.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import threading
import time
import traceback
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pypulang.backends.kaidaw.state import SongState
from pypulang.backends.kaidaw.sync import SyncReport, apply_overrides
from pypulang.compiler.dialects import daw, intent, score
from pypulang.compiler.pipeline import CompileResult
from pypulang.pull_region import pull_region
from pypulang.session import Session
from pypulang.songfile import load_song

# A section that names no phrases is heard in fours
DEFAULT_PHRASE = 4


def _project(module: Any) -> daw.ProjectOp:
    for op in module.body.block.ops:
        if isinstance(op, daw.ProjectOp):
            return op
    raise ValueError("Expected a daw.project")


def _top(module: Any, kind: type) -> Any:
    return next((o for o in module.body.block.ops if isinstance(o, kind)), None)


def _form(result: CompileResult, ppq: int) -> dict[str, Any]:
    """
    Where the song's places are, in ticks: each section as played, its bars, its marks
    and its phrases.
    """
    piece = _top(result.stages["intent"], intent.PieceOp)
    written = {s.section.data: s for s in piece.sections()} if piece is not None else {}
    form: list[dict[str, Any]] = []
    bars: list[int] = []
    phrases: list[int] = []
    numbers: Counter[str] = Counter()
    for s in _top(result.stages["score"], score.ScoreOp).sections():
        name = s.section.data
        numbers[name] += 1
        meter = s.meter.data
        start = int(s.start.data * ppq)
        bar = int(meter.beats_per_bar * ppq)
        count = s.bars.value.data
        section = written.get(name)
        marks = []
        for mark, (first, last) in (section.mark_list() if section is not None else {}).items():
            marks.append(
                {
                    "name": mark,
                    "first": first,
                    "last": last,
                    "from": start + (first - 1) * bar,
                    "to": start + last * bar,
                }
            )
        lengths = (section.phrase_list() if section is not None else []) or [DEFAULT_PHRASE]
        starts, at, i = [], 0, 0
        while at < count:
            starts.append(start + at * bar)
            at += lengths[i % len(lengths)]
            i += 1
        bars.extend(start + i * bar for i in range(count))
        phrases.extend(starts)
        form.append(
            {
                "tag": s.tag,
                "section": name,
                "number": numbers[name],
                "start": start,
                "end": start + count * bar,
                "firstBar": s.start_bar.value.data,
                "bars": count,
                "barTicks": bar,
                "meter": [meter.numerator, meter.denominator],
                "marks": marks,
                "phrases": starts,
            }
        )
    return {
        "form": form,
        "bars": bars,
        "phrases": phrases,
        "end": form[-1]["end"] if form else 0,
    }


def compile_parts(song_path: str | Path, result: CompileResult | None = None) -> dict[str, Any]:
    """
    Compile a song with its overrides and flatten every part to absolute ticks.

    Args:
        song_path: The song
        result: A compile of it to the daw stage, with its edits, when one is at hand.
            It is not changed.

    Returns:
        `{"title", "ppq", "tempo", "meters", "form", "bars", "phrases", "end", "parts",
        "warnings"}`. A note is `[start, duration, pitch, velocity]`; a controller lane
        maps its name (`pitchbend`, `pressure`, `cc1`, ...) to `[[tick, value], ...]`
        with values from 0 to 1. Tracks with no clips, such as the master and effect
        returns, are left out. `tempo` is `[[tick, bpm], ...]`, each held until the
        next; `meters` is `[[tick, numerator, denominator], ...]`. `form` lists each
        section as played (tag, section, number, start, end, firstBar, bars, barTicks,
        meter, marks, phrases); `bars` and `phrases` are every bar's and every phrase's
        first tick, and `end` is where the last section ends.
    """
    path = Path(song_path)
    result = result if result is not None else load_song(path).compile()
    # Overrides are written into a copy, so a compile kept elsewhere stays as it was
    module = result.daw.clone()
    report = SyncReport()
    # The same rewrite a push makes, so a plugin plays the hand edits kept beside the song
    apply_overrides(module, SongState.beside(path).load_overrides(), report)
    project = _project(module)

    parts: dict[str, dict[str, Any]] = {}
    for track in project.tracks():
        clips = track.clips()
        if not clips:
            continue
        notes: list[list[int]] = []
        lanes: dict[str, list[list[float]]] = {}
        for clip in clips:
            base = clip.start.value.data
            for note in clip.notes():
                pitch, start, dur, vel = note.as_tuple()
                notes.append([base + start, dur, pitch, vel])
            for lane in clip.controllers():
                points = lanes.setdefault(lane.controller.data, [])
                points.extend([base + tick, value] for tick, value in lane.point_list())
        notes.sort()
        for points in lanes.values():
            points.sort(key=lambda p: p[0])
        parts[track.track.data] = {"role": track.role.data, "notes": notes, "controllers": lanes}

    ppq = project.ppq.value.data
    tempo = sorted([t.at.value.data, t.bpm.value.data] for t in project.tempos())
    if not tempo or tempo[0][0] > 0:
        tempo.insert(0, [0, tempo[0][1] if tempo else 120.0])
    meters = sorted(
        [m.at.value.data, m.numerator.value.data, m.denominator.value.data]
        for m in project.meters()
    )
    return {
        "title": project.title.data,
        "ppq": ppq,
        "tempo": tempo,
        "meters": meters,
        **_form(result, ppq),
        "parts": parts,
        "warnings": [*result.warnings, *report.warnings],
    }


def changes(old: dict[str, Any] | None, new: dict[str, Any]) -> list[dict[str, Any]]:
    """
    What a recompile changed: for each part that sounds different, the bars it differs
    in, as `{"part", "bars": [[first, last], ...], "from", "to"}` with bars counted
    from 1 and `from`/`to` the ticks those bars cover. A part added or removed counts
    over every bar it plays in. Nothing for a part that plays the same.
    """
    if old is None:
        return []
    starts = new["bars"] or [0]
    end = new["end"]

    def bar(tick: int) -> int:
        return max(0, bisect.bisect_right(starts, tick) - 1)

    out = []
    empty: dict[str, Any] = {"notes": [], "controllers": {}}
    for name in sorted(set(old["parts"]) | set(new["parts"])):
        a = old["parts"].get(name) or empty
        b = new["parts"].get(name) or empty
        touched: set[int] = set()
        diff = Counter(map(tuple, a["notes"]))
        diff.subtract(Counter(map(tuple, b["notes"])))
        for (start, dur, *_), count in diff.items():
            if count:
                touched.update(range(bar(start), bar(max(start, start + dur - 1)) + 1))
        for lane in set(a["controllers"]) | set(b["controllers"]):
            points = Counter(map(tuple, a["controllers"].get(lane, [])))
            points.subtract(Counter(map(tuple, b["controllers"].get(lane, []))))
            touched.update(bar(int(tick)) for (tick, _), count in points.items() if count)
        if not touched:
            continue
        ranges: list[list[int]] = []
        for index in sorted(touched):
            if ranges and index == ranges[-1][1]:
                ranges[-1][1] = index + 1
            else:
                ranges.append([index, index + 1])
        first, last = ranges[0][0], ranges[-1][1]
        out.append(
            {
                "part": name,
                "bars": [[lo + 1, hi] for lo, hi in ranges],
                "from": starts[first] if first < len(starts) else end,
                "to": starts[last] if last < len(starts) else max(end, starts[-1]),
            }
        )
    return out


def merge(lists: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Several recompiles' changes as one: each part's bars, joined."""
    by_part: dict[str, set[int]] = {}
    span: dict[str, list[int]] = {}
    for entries in lists:
        for entry in entries:
            bars = by_part.setdefault(entry["part"], set())
            for first, last in entry["bars"]:
                bars.update(range(first, last + 1))
            lo, hi = span.get(entry["part"], [entry["from"], entry["to"]])
            span[entry["part"]] = [min(lo, entry["from"]), max(hi, entry["to"])]
    out = []
    for name in sorted(by_part):
        ranges: list[list[int]] = []
        for number in sorted(by_part[name]):
            if ranges and number == ranges[-1][1] + 1:
                ranges[-1][1] = number
            else:
                ranges.append([number, number])
        out.append({"part": name, "bars": ranges, "from": span[name][0], "to": span[name][1]})
    return out


def summary(entries: list[dict[str, Any]]) -> str:
    """Changes as a person would say them: "lead bars 33-40, bass bar 2"."""
    if not entries:
        return "nothing sounds different"
    words = []
    for entry in entries:
        spans = [
            f"{first}" if first == last else f"{first}-{last}" for first, last in entry["bars"]
        ]
        word = "bar" if len(spans) == 1 and "-" not in spans[0] else "bars"
        words.append(f"{entry['part']} {word} {', '.join(spans)}")
    return ", ".join(words)


class LiveSong:
    """
    One song, recompiled when its file or its overrides change on disk, and the
    session of whoever is listening to it.
    """

    def __init__(self, song_path: str | Path, compile: Callable[[], CompileResult] | None = None):
        self.path = Path(song_path)
        self.state = SongState.beside(self.path)
        self.session = Session(self.state.directory)
        # How to compile the song with its edits; `pulang serve` shares its compile cache
        self._compile = compile or (lambda: load_song(self.path).compile())
        self._guard = threading.Lock()
        self._compiled_for: tuple[float, ...] | None = None
        self._parts: dict[str, Any] | None = None
        self._error: str | None = None
        self._version = 0
        self._seconds = 0.0  # how long the last compile took
        # Each version's changes from the one before, for players a few versions behind
        self._history: deque[tuple[int, list[dict[str, Any]]]] = deque(maxlen=32)
        # Bumped by every compile, failed or not, and every session change: what
        # /live/watch waits on
        self._rev = 0
        self._changed = threading.Condition()
        self._watching: threading.Thread | None = None
        # The pages waiting on /live/watch, by id, and when each last asked
        self._seen: dict[str, float] = {}
        # Names what the parts were compiled from, across servers: a plugin that outlives
        # one `pulang serve` must not take another song's first compile for its own, and
        # a song saved again unchanged (or rewritten by a checkout) is still the same song
        self._build = ""
        self._pulling = threading.Lock()

    def _files(self) -> tuple[float, ...]:
        files = [self.path, self.state.directory / "overrides.json"]
        return tuple(f.stat().st_mtime if f.exists() else 0.0 for f in files)

    def stamp(self) -> str:
        """Changes whenever what a plugin should play might have. Cheap: no compile."""
        return ":".join(f"{t:.6f}" for t in self._files())

    def _content(self) -> str:
        """
        The song and its overrides by what they say, not when or how they were written: an
        overrides file with nothing in it is no overrides file.
        """
        digest = hashlib.sha256(str(self.path.resolve()).encode())
        digest.update(b"\0" + self.path.read_bytes())
        overrides = asdict(self.state.load_overrides())
        if any(overrides.values()):
            digest.update(b"\0" + json.dumps(overrides, sort_keys=True).encode())
        return f"{self.path.name}@{digest.hexdigest()[:16]}"

    def current(self, since: int | None = None) -> dict[str, Any]:
        """
        The parts for the files as they are now, compiling if they changed.

        With `since`, a version the caller already has, also what changed after it:
        `changes` lists each part and the bars it differs in, or is None when that
        version is too old to say (then treat everything as changed).
        """
        with self._guard:
            files = self._files()
            if files != self._compiled_for:
                began = time.perf_counter()
                try:
                    content = self._content()
                    parts = compile_parts(self.path, self._compile())
                    self._history.append((self._version + 1, changes(self._parts, parts)))
                    self._parts = parts
                    self._error = None
                    self._version += 1
                    self._build = content
                except Exception:  # noqa: BLE001 — keep playing the last song that compiled
                    self._error = traceback.format_exc(limit=6)
                self._seconds = time.perf_counter() - began
                self._compiled_for = files
                self._bump()
            now: dict[str, Any] = {
                "stamp": ":".join(f"{t:.6f}" for t in files),
                "version": self._version,
                "build": self._build,
                "error": self._error,
                "seconds": round(self._seconds, 3),
                "song": self._parts,
            }
            if since is not None:
                now["changes"] = self._since(since)
                now["summary"] = summary(now["changes"]) if now["changes"] is not None else ""
            return now

    def _since(self, version: int) -> list[dict[str, Any]] | None:
        if version >= self._version:
            return []
        if version <= 0:
            return None
        oldest = self._history[0][0] if self._history else self._version + 1
        if version + 1 < oldest:
            return None
        return merge([c for v, c in self._history if v > version])

    # -- waiting for something to change ------------------------------------------------

    def _bump(self) -> None:
        with self._changed:
            self._rev += 1
            self._changed.notify_all()

    def rev(self) -> int:
        with self._changed:
            return self._rev

    def wait(self, rev: int, timeout: float = 20.0, who: str = "") -> dict[str, Any]:
        """
        Wait until something differs from `rev` (a compile, a failed compile, the
        session), or `timeout` seconds pass, then say where things stand. Cheap: the
        song itself is fetched from /live/song only when `version` moved. `who` names
        the page waiting, so `listeners` can say whether anyone is.
        """
        with self._changed:
            if who:
                self._seen[who] = time.monotonic() + timeout
            self._changed.wait_for(lambda: self._rev != rev, timeout)
            now = self._rev
            if who:
                self._seen[who] = time.monotonic()
        return {
            "rev": now,
            "version": self._version,
            "error": self._error,
            "seconds": round(self._seconds, 3),
            "session": self.session.get(),
        }

    def listeners(self) -> int:
        """How many pages are waiting on the song, or were a moment ago."""
        with self._changed:
            now = time.monotonic()
            return sum(1 for t in self._seen.values() if t > now - 5)

    def watch(self, interval: float = 0.1) -> None:
        """Compile as soon as the song or its overrides are saved, in the background."""
        if self._watching is not None:
            return

        def run() -> None:
            while True:
                time.sleep(interval)
                try:
                    if self._files() != self._compiled_for:
                        self.current()
                except Exception:  # noqa: BLE001 — a file mid-save; the next look will do
                    pass

        self._watching = threading.Thread(target=run, name="pulang-watch", daemon=True)
        self._watching.start()

    # -- the session --------------------------------------------------------------------

    def set_session(self, changes: dict[str, Any], by: str = "") -> dict[str, Any]:
        state = self.session.update(changes, by)
        self._bump()
        return state

    def set_sketch(self, part: str, sound: str | None) -> dict[str, str]:
        parts = self.session.set_sketch(part, sound)
        self._bump()
        return parts

    def part(self, name: str) -> dict[str, Any]:
        """What one plugin needs: its part, the names it could pick, and the state."""
        now = self.current()
        song = now["song"] or {"ppq": 960, "parts": {}, "title": self.path.stem, "warnings": []}
        parts = song["parts"]
        return {
            "stamp": now["stamp"],
            "version": now["version"],
            "build": now["build"],
            "error": now["error"],
            "title": song["title"],
            "ppq": song["ppq"],
            "parts": sorted(parts),
            "name": name,
            "part": parts.get(name),
        }

    def pull(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        Keep what a printed region played as edits of the song (see `pypulang.pull_region`).

        Refused when the song no longer compiles, or has changed since the part was printed:
        then the region and the song differ by more than the hand edits.
        """
        with self._pulling:
            now = self.current()
            if now["error"]:
                return {
                    "ok": False,
                    "error": "The song doesn't compile, so the region can't be read against it",
                }
            printed = body.get("printedBuild") or ""
            if printed and printed != now["build"]:
                return {
                    "ok": False,
                    "error": "The song has changed since this part was printed: print it again, "
                    "then edit the new region",
                }
            try:
                report = pull_region(
                    self.path,
                    str(body["name"]),
                    body.get("notes") or [],
                    body.get("covered") or [],
                    int(body.get("ppq") or 960),
                )
            except KeyError as error:
                return {"ok": False, "error": str(error).strip("'\"")}
            after = self.current()
            return {
                "ok": True,
                "summary": report.summary(),
                "build": after["build"],
                "version": after["version"],
                "unchanged": report.unchanged,
                "changed": len(report.moved),
                "removed": len(report.removed),
                "added": len(report.added),
                "ignored": report.ignored,
            }
