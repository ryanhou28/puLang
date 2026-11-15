"""
Reading a printed region back into the song.

A part printed to a DAW region can be edited there, note by note. The puLang plugin on the
track hears the region as it plays and sends what it heard: each note with its tick, length,
pitch and velocity, and the stretches of the song that were played. This compares that with
what the song's source produces there and keeps the difference as edits, the same edits
`pulang pull` keeps from kaiDAW, in the song's `overrides.json`:

- a note heard as the source has it needs no edit;
- a note heard a little off (moved, a new length or velocity, a new pitch at the same time)
  is an edit of that note, at its location;
- a note the source has that was not heard, in a stretch that was played, was deleted;
- a note heard that the source does not have was drawn, and is kept in its section's clip.

Only the stretches that were played are compared, so playing the bars you changed is
enough, and their note edits are rewritten from the reading: whatever they said before, they
now say exactly how the region differs from the source there. Notes near each other are
paired as a whole (a transposed chord keeps its voices), each cluster at the least cost.

Two things a DAW does at the edges are not edits: a note it restarts where playback begins
(it chases notes already sounding) and a note it cuts where playback stops or a cycle turns.
The first is ignored when the source holds a note near it there, and the second is matched
without its length.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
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
    saved: bool = False  # whether the song's overrides changed

    @property
    def edits(self) -> int:
        return len(self.moved) + len(self.removed) + len(self.added)

    def summary(self) -> str:
        if not self.edits:
            return (
                f"No edits: the region plays these bars as the song does ({self.unchanged} notes)"
                + ("; the edits they had are gone" if self.saved else "")
            )
        parts = []
        if self.moved:
            parts.append(f"{len(self.moved)} changed")
        if self.removed:
            parts.append(f"{len(self.removed)} removed")
        if self.added:
            parts.append(f"{len(self.added)} added")
        verb = "Kept" if self.saved else "Already kept"
        return f"{verb} {self.edits} edit(s) from the region: " + ", ".join(parts)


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
    # earlier and still holds there, not a new one. The region may have been transposed,
    # so a held note near in pitch counts; each held note explains one restart.
    held = [
        e for e in expected if any(e.start < a - EDGE and e.start + e.note[2] > a for a in starts)
    ]
    ignored = 0
    for h in sorted(pool, key=lambda h: h.start):
        if not _at_edge(h.start, starts):
            continue
        near = [
            e
            for e in held
            if e.start < h.start - EDGE
            and e.start + e.note[2] > h.start
            and abs(e.note[0] - h.pitch) <= NEAR_PITCH
        ]
        if near:
            held.remove(min(near, key=lambda e: abs(e.note[0] - h.pitch)))
            pool.remove(h)
            ignored += 1

    # Then the pairing that explains the most: a note heard a little off is that note edited,
    # the same pitch moved or a new pitch at the same time. Nearby notes compete (a chord
    # transposed puts each new pitch near another voice's old one), so each cluster of them is
    # paired as a whole, at the least cost, a note left over costing more than any edit.
    edges: dict[tuple[int, int], float] = {}
    for i, e in enumerate(left):
        pitch, _, dur, vel = e.note
        for j, h in enumerate(pool):
            dt, dp = abs(h.start - e.start), abs(h.pitch - pitch)
            if (dp == 0 and dt <= NEAR_TIME) or (dt <= EDGE and dp <= NEAR_PITCH):
                edges[i, j] = (
                    dt + 40 * dp + (0 if h.cut else abs(h.dur - dur) / 8) + abs(h.vel - vel) / 4
                )
    pairs = [(left[i], pool[j]) for i, j in _assign(len(left), len(pool), edges)]
    used_e = {id(e) for e, _ in pairs}
    used_h = {id(h) for _, h in pairs}
    missing = [e for e in left if id(e) not in used_e]
    extra = [h for h in pool if id(h) not in used_h]
    return pairs, missing, extra, unchanged, ignored


LEFT_OVER = 400  # what a note neither heard nor explained costs, against an edit's cost


def _assign(n: int, m: int, edges: dict[tuple[int, int], float]) -> list[tuple[int, int]]:
    """
    Pair expected notes 0..n-1 with heard notes 0..m-1 along `edges`, at the least cost.

    The candidates fall into clusters of notes near each other. A cluster small enough is
    solved exactly; a long one (a ride cymbal's run of the same pitch) nearest-first.
    """
    parent = list(range(n + m))

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in edges:
        parent[root(i)] = root(n + j)
    clusters: dict[int, tuple[list[int], list[int]]] = {}
    for i, j in edges:
        es, hs = clusters.setdefault(root(i), ([], []))
        if i not in es:
            es.append(i)
        if j not in hs:
            hs.append(j)

    chosen: list[tuple[int, int]] = []
    for es, hs in clusters.values():
        if len(es) <= 8 and len(hs) <= 8:
            chosen.extend(_exact(es, hs, edges))
        else:
            used_e: set[int] = set()
            used_h: set[int] = set()
            for (i, j), _ in sorted(
                ((k, c) for k, c in edges.items() if k[0] in es), key=lambda kc: kc[1]
            ):
                if i not in used_e and j not in used_h:
                    used_e.add(i)
                    used_h.add(j)
                    chosen.append((i, j))
    return chosen


def _exact(
    es: list[int], hs: list[int], edges: dict[tuple[int, int], float]
) -> list[tuple[int, int]]:
    best: dict[tuple[int, int], tuple[float, list[tuple[int, int]]]] = {}

    def solve(k: int, taken: int) -> tuple[float, list[tuple[int, int]]]:
        if k == len(es):
            return LEFT_OVER * (len(hs) - bin(taken).count("1")), []
        if (k, taken) in best:
            return best[k, taken]
        cost, rest = solve(k + 1, taken)
        result = (cost + LEFT_OVER, rest)
        for b, j in enumerate(hs):
            if taken >> b & 1 or (es[k], j) not in edges:
                continue
            cost, rest = solve(k + 1, taken | 1 << b)
            cost += edges[es[k], j]
            if cost < result[0]:
                result = (cost, [(es[k], j), *rest])
        best[k, taken] = result
        return result

    return solve(0, 0)[1]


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
    played: list[tuple[int, int]],
    report: PullReport,
) -> None:
    """
    Rewrite the note edits of the bars that were played from what was read there.

    The comparison was with the song's source, so the bars played get exactly the edits that
    take the source to what the region plays: the edits they had go, and these take their
    place. Undoing a change in the region and reading it again leaves no edit behind.
    """
    track = set(clips)

    for loc in list(overrides.notes):
        clip = "/".join(loc.split("/")[:2])
        if clip in track and _covered(clips[clip][0] + overrides.notes[loc]["base"][1], played):
            del overrides.notes[loc]
    for clip in list(overrides.added):
        if clip not in track:
            continue
        kept = [
            i for i in overrides.added[clip] if not _covered(clips[clip][0] + i["note"][1], played)
        ]
        if kept:
            overrides.added[clip] = kept
        else:
            del overrides.added[clip]

    for e, h in pairs:
        dur = e.note[2] if h.cut else h.dur
        now = [h.pitch, h.start - e.clip_start, dur, h.vel]
        if now == list(e.note):
            report.unchanged += 1
            continue
        overrides.notes[e.loc] = {"note": now, "base": list(e.note)}
        report.moved.append(e.loc)

    for e in missing:
        overrides.notes[e.loc] = {"deleted": True, "base": list(e.note)}
        report.removed.append(e.loc)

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
    before = json.dumps(asdict(overrides), sort_keys=True)
    # Compared with the source, its edits above the notes and its clips as moved by hand,
    # but none of its note edits: those are what the reading decides
    source = replace(overrides, notes={}, added={})
    rows, clips, project_ppq = expected_notes(song_path, track, source)
    scale = project_ppq / ppq if ppq else 1

    def ticks(value: float) -> int:
        return round(value * scale)

    notes = [Heard(ticks(s), ticks(d), int(p), int(v), bool(c)) for s, d, p, v, c in heard]
    played = [(ticks(a), ticks(b)) for a, b in covered if b > a]

    report = PullReport()
    pairs, missing, extra, report.unchanged, report.ignored = compare(rows, notes, played)
    keep(overrides, pairs, missing, extra, clips, played, report)
    report.saved = json.dumps(asdict(overrides), sort_keys=True) != before
    if report.saved:
        state.save_overrides(overrides)
    return report
