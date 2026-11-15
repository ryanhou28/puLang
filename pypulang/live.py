"""
The song as a plugin plays it: each part's notes and controller lanes, in ticks from
the start of the song.

A puLang plugin sits on a DAW track (in Logic, the MIDI FX slot above the instrument),
asks `pulang serve` for its part, and plays it from the host's playhead. The host owns
the sound, the mix and the transport; the song owns the notes. Nothing is pushed into
the DAW: a plugin polls `/live/stamp` and fetches its part again when the song or its
overrides change, so saving the song file is all it takes to hear the change.

A compile that fails keeps the last one that worked, with the error beside it, so a
typo in the song never silences a playing loop.
"""

from __future__ import annotations

import hashlib
import json
import threading
import traceback
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pypulang.backends.kaidaw.state import SongState
from pypulang.backends.kaidaw.sync import SyncReport, apply_overrides
from pypulang.compiler.dialects import daw
from pypulang.pull_region import pull_region
from pypulang.songfile import load_song


def _project(module: Any) -> daw.ProjectOp:
    for op in module.body.block.ops:
        if isinstance(op, daw.ProjectOp):
            return op
    raise ValueError("Expected a daw.project")


def compile_parts(song_path: str | Path) -> dict[str, Any]:
    """
    Compile a song with its overrides and flatten every part to absolute ticks.

    Returns:
        `{"title", "ppq", "parts": {name: {"role", "notes", "controllers"}}, "warnings"}`.
        A note is `[start, duration, pitch, velocity]`; a controller lane maps its name
        (`pitchbend`, `pressure`, `cc1`, ...) to `[[tick, value], ...]` with values from
        0 to 1. Tracks with no clips, such as the master and effect returns, are left out.
    """
    path = Path(song_path)
    result = load_song(path).compile()
    module = result.daw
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

    return {
        "title": project.title.data,
        "ppq": project.ppq.value.data,
        "parts": parts,
        "warnings": [*result.warnings, *report.warnings],
    }


class LiveSong:
    """One song, recompiled when its file or its overrides change on disk."""

    def __init__(self, song_path: str | Path):
        self.path = Path(song_path)
        self.state = SongState.beside(self.path)
        self._guard = threading.Lock()
        self._compiled_for: tuple[float, ...] | None = None
        self._parts: dict[str, Any] | None = None
        self._error: str | None = None
        self._version = 0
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

    def current(self) -> dict[str, Any]:
        """The parts for the files as they are now, compiling if they changed."""
        with self._guard:
            files = self._files()
            if files != self._compiled_for:
                try:
                    content = self._content()
                    self._parts = compile_parts(self.path)
                    self._error = None
                    self._version += 1
                    self._build = content
                except Exception:  # noqa: BLE001 — keep playing the last song that compiled
                    self._error = traceback.format_exc(limit=6)
                self._compiled_for = files
            return {
                "stamp": ":".join(f"{t:.6f}" for t in files),
                "version": self._version,
                "build": self._build,
                "error": self._error,
                "song": self._parts,
            }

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
