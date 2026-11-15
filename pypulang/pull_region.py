"""
Reading a printed region back into the song.

A part printed to a DAW region can be edited there, note by note. The puLang plugin on the
track hears the region as it plays and sends what it heard: each note with its tick, length,
pitch and velocity, and the stretches of the song that were played. This compares that with
what the song produces and keeps the difference as edits, the same edits `pulang pull` keeps
from kaiDAW, in the song's `overrides.json`:

- a note heard as the song has it is unchanged;
- a note heard a little off (moved, a new length or velocity, a new pitch at the same time)
  is an edit of that note, at its location;
- a note the song has that was not heard, in a stretch that was played, was deleted;
- a note heard that the song does not have was drawn, and is kept in its section's clip.

Only the stretches that were played are compared, so playing the bars you changed is
enough. Two things a DAW does at the edges are not edits: a note it restarts where playback
begins (it chases notes already sounding) and a note it cuts where playback stops or a cycle
turns. The first is ignored unless the song starts a note there, and the second is matched
without its length.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pypulang.backends.kaidaw.state import Overrides, SongState
from pypulang.backends.kaidaw.sync import SyncReport, apply_overrides
from pypulang.compiler.dialects import daw
from pypulang.compiler.locs import loc_key
from pypulang.songfile import load_song

EDGE = 2  # ticks: how near a played stretch's start or end counts as at it
NEAR_TIME = 480  # ticks: how far a note can move and still be the same note (an eighth)
NEAR_PITCH = 12  # semitones: how far a note at the same time can change pitch


@dataclass
class Expected:
    """A note the song plays now, with where it lives."""

    loc: str
    clip: str
    clip_start: int
    note: tuple[int, int, int, int]  # pitch, start in its clip, duration, velocity
    added: bool  # drawn by hand before, so it lives in `overrides.added`

    @property
    def start(self) -> int:
        return self.clip_start + self.note[1]


@dataclass
class Heard:
    start: int
    dur: int
    pitch: int
    vel: int
    cut: bool  # ended by playback stopping or a cycle turning, so its length is unknown


@dataclass
class PullReport:
    unchanged: int = 0
    moved: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    ignored: int = 0  # notes restarted at the start of a played stretch

    @property
    def edits(self) -> int:
        return len(self.moved) + len(self.removed) + len(self.added)

    def summary(self) -> str:
        if not self.edits:
            return (
                f"No edits: the region plays the part as the song has it ({self.unchanged} notes)"
            )
        parts = []
        if self.moved:
            parts.append(f"{len(self.moved)} changed")
        if self.removed:
            parts.append(f"{len(self.removed)} removed")
        if self.added:
            parts.append(f"{len(self.added)} added")
        return f"Kept {self.edits} edit(s) from the region: " + ", ".join(parts)


def expected_notes(
    song_path: str | Path, track: str, overrides: Overrides
) -> tuple[list[Expected], dict[str, tuple[int, int]], int]:
    """The part's notes as the song plays them now, edits included, its clips and its PPQ."""
    module = load_song(song_path).compile().daw
    apply_overrides(module, overrides, SyncReport())
    project = next(op for op in module.body.block.ops if isinstance(op, daw.ProjectOp))
    found = next((t for t in project.tracks() if t.track.data == track), None)
    if found is None:
        raise KeyError(f"The song has no part named {track!r}")
    rows: list[Expected] = []
    clips: dict[str, tuple[int, int]] = {}
    for clip in found.clips():
        key, start = clip.key.data, clip.start.value.data
        clips[key] = (start, clip.length.value.data)
        for note in clip.notes():
            loc = loc_key(note.location)
            rows.append(Expected(loc, key, start, note.as_tuple(), "/added/" in loc))
    return rows, clips, project.ppq.value.data


def _covered(start: int, covered: list[tuple[int, int]]) -> bool:
    return any(a <= start < b for a, b in covered)


def _at_edge(tick: int, edges: list[int]) -> bool:
    return any(abs(tick - e) <= EDGE for e in edges)


def compare(
    expected: list[Expected], heard: list[Heard], covered: list[tuple[int, int]]
) -> tuple[list[tuple[Expected, Heard]], list[Expected], list[Heard], int, int]:
    """
    Pair what was heard with what the song has, in the played stretches.

    Returns:
        (changed pairs, notes not heard, notes not in the song, unchanged, ignored)
    """
    starts = [a for a, _ in covered]
    ends = [b for _, b in covered]
    want = [e for e in expected if _covered(e.start, covered)]
    got = [h for h in heard if _covered(h.start, covered)]
    for h in got:
        h.cut = h.cut or _at_edge(h.start + h.dur, ends)

    # The same note, exactly (a cut note's length cannot be compared)
    unchanged = 0
    left: list[Expected] = []
    pool = list(got)
    for e in sorted(want, key=lambda e: e.start):
        pitch, _, dur, vel = e.note
        match = next(
            (
                h
                for h in pool
                if h.start == e.start
                and h.pitch == pitch
                and h.vel == vel
                and (h.cut or h.dur == dur)
            ),
            None,
        )
        if match is None:
            left.append(e)
        else:
            pool.remove(match)
            unchanged += 1

    # A note restarted where playback began is the DAW chasing a note the song started
    # earlier and still holds there, not a new one
    def held_into(tick: int, pitch: int) -> bool:
        return any(
            e.note[0] == pitch and e.start < tick - EDGE and e.start + e.note[2] > tick
            for e in expected
        )

    ignored = 0
    for h in list(pool):
        if _at_edge(h.start, starts) and held_into(h.start, h.pitch):
            pool.remove(h)
            ignored += 1

    # Then the nearest of what is left: the same pitch moved, or a new pitch at the same time
    candidates = []
    for e in left:
        pitch, _, dur, vel = e.note
        for h in pool:
            dt, dp = abs(h.start - e.start), abs(h.pitch - pitch)
            if (dp == 0 and dt <= NEAR_TIME) or (dt <= EDGE and dp <= NEAR_PITCH):
                cost = dt + 40 * dp + (0 if h.cut else abs(h.dur - dur) / 8) + abs(h.vel - vel) / 4
                candidates.append((cost, id(e), id(h), e, h))
    candidates.sort(key=lambda c: c[0])
    pairs: list[tuple[Expected, Heard]] = []
    used_e: set[int] = set()
    used_h: set[int] = set()
    for _, ie, ih, e, h in candidates:
        if ie in used_e or ih in used_h:
            continue
        used_e.add(ie)
        used_h.add(ih)
        pairs.append((e, h))
    missing = [e for e in left if id(e) not in used_e]
    extra = [h for h in pool if id(h) not in used_h]
    return pairs, missing, extra, unchanged, ignored


def _clip_for(start: int, clips: dict[str, tuple[int, int]]) -> str | None:
    inside = [k for k, (a, n) in clips.items() if a <= start < a + n]
    if inside:
        return inside[0]
    before = [(a, k) for k, (a, _) in clips.items() if a <= start]
    return (
        max(before)[1]
        if before
        else (min((a, k) for k, (a, _) in clips.items())[1] if clips else None)
    )


def keep(
    overrides: Overrides,
    pairs: list[tuple[Expected, Heard]],
    missing: list[Expected],
    extra: list[Heard],
    clips: dict[str, tuple[int, int]],
    report: PullReport,
) -> None:
    """Write what was read into the overrides, as `capture` does for kaiDAW."""

    def drawn(e: Expected) -> dict[str, Any] | None:
        return next(
            (item for item in overrides.added.get(e.clip, []) if item["key"] == e.loc), None
        )

    for e, h in pairs:
        dur = e.note[2] if h.cut else h.dur
        now = [h.pitch, h.start - e.clip_start, dur, h.vel]
        report.moved.append(e.loc)
        if e.added:
            item = drawn(e)
            if item is not None:
                item["note"] = now
            continue
        existing = overrides.notes.get(e.loc)
        base = existing["base"] if existing else list(e.note)
        if now == base:
            overrides.notes.pop(e.loc, None)
        else:
            overrides.notes[e.loc] = {"note": now, "base": base}

    for e in missing:
        report.removed.append(e.loc)
        if e.added:
            item = drawn(e)
            if item is not None:
                overrides.added[e.clip].remove(item)
                if not overrides.added[e.clip]:
                    del overrides.added[e.clip]
            continue
        existing = overrides.notes.get(e.loc)
        base = existing["base"] if existing else list(e.note)
        overrides.notes[e.loc] = {"deleted": True, "base": base}

    # A note heard where one was deleted before brings that note back, rather than being drawn
    # on top of the deletion
    deleted = {
        loc: entry
        for loc, entry in overrides.notes.items()
        if entry.get("deleted") and "/".join(loc.split("/")[:2]) in clips
    }
    for h in list(extra):
        best = None
        for loc, entry in deleted.items():
            clip_start = clips["/".join(loc.split("/")[:2])][0]
            pitch, start, _, _ = entry["base"]
            dt, dp = abs(h.start - (clip_start + start)), abs(h.pitch - pitch)
            if (dp == 0 and dt <= NEAR_TIME) or (dt <= EDGE and dp <= NEAR_PITCH):
                cost = dt + 40 * dp
                if best is None or cost < best[0]:
                    best = (cost, loc, clip_start)
        if best is None:
            continue
        _, loc, clip_start = best
        base = deleted.pop(loc)["base"]
        now = [h.pitch, h.start - clip_start, h.dur, h.vel]
        if now == base:
            overrides.notes.pop(loc)
        else:
            overrides.notes[loc] = {"note": now, "base": base}
        extra.remove(h)
        report.moved.append(loc)

    for h in extra:
        clip = _clip_for(h.start, clips)
        if clip is None:
            continue
        start = h.start - clips[clip][0]
        taken = {item["key"] for item in overrides.added.get(clip, [])}
        n = 0
        while f"{clip}/added/{start}:{h.pitch}:{n}" in taken:
            n += 1
        key = f"{clip}/added/{start}:{h.pitch}:{n}"
        overrides.added.setdefault(clip, []).append(
            {"key": key, "note": [h.pitch, start, h.dur, h.vel]}
        )
        report.added.append(key)


def pull_region(
    song_path: str | Path,
    track: str,
    heard: list[list[Any]],
    covered: list[list[int]],
    ppq: int = 960,
) -> PullReport:
    """
    Keep what a printed region plays as edits of the song.

    Args:
        heard: `[start, duration, pitch, velocity, cut]` per note, ticks from the song's start
        covered: `[from, to]` ticks of each stretch that was played
        ppq: Ticks per quarter note of what was heard
    """
    state = SongState.beside(song_path)
    overrides = state.load_overrides()
    rows, clips, project_ppq = expected_notes(song_path, track, overrides)
    scale = project_ppq / ppq if ppq else 1

    def ticks(value: float) -> int:
        return round(value * scale)

    notes = [Heard(ticks(s), ticks(d), int(p), int(v), bool(c)) for s, d, p, v, c in heard]
    played = [(ticks(a), ticks(b)) for a, b in covered if b > a]

    report = PullReport()
    pairs, missing, extra, report.unchanged, report.ignored = compare(rows, notes, played)
    keep(overrides, pairs, missing, extra, clips, report)
    if report.edits:
        state.save_overrides(overrides)
    return report
