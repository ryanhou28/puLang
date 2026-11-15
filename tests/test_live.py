"""
The parts a puLang plugin plays: flattened from the compiled project, with the song's
overrides applied, recompiled when the song changes and kept when it stops compiling.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pypulang.backends.kaidaw.state import SongState
from pypulang.live import LiveSong, compile_parts
from pypulang.serve import Companion, _Handler
from pypulang.songfile import load_song

SONG = """
from pypulang import *

with piece(tempo=100, key="D minor", title="live") as song:
    a = song.section("a", bars=2)
    a.chart("Dm9 | A7")
    a.track("lead", role=Role.MELODY).line("d5/4 e5 f5 a5 | g5/2 e5")
    a.track("bass", role=Role.BASS).pattern(root_quarters)
    b = a.transform("b", transpose=2)
    song.form([a, b])
"""


@pytest.fixture
def song_path(tmp_path):
    path = tmp_path / "live_song.py"
    path.write_text(SONG)
    return path


def _touch(path, seconds):
    """Move a file's mtime so a change is seen even within the clock's resolution."""
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + seconds))


def _daw_tracks(path):
    module = load_song(path).compile().daw
    project = next(iter(module.body.block.ops))
    return {t.track.data: t for t in project.tracks()}


def test_parts_are_the_clips_notes_in_song_ticks(song_path):
    parts = compile_parts(song_path)
    assert parts["ppq"] == 960
    assert set(parts["parts"]) == {"lead", "bass"}

    for name, track in _daw_tracks(song_path).items():
        expected = sorted(
            [
                clip.start.value.data + n.as_tuple()[1],
                n.as_tuple()[2],
                n.as_tuple()[0],
                n.as_tuple()[3],
            ]
            for clip in track.clips()
            for n in clip.notes()
        )
        assert parts["parts"][name]["notes"] == expected

    # Section b follows a, two bars of 4/4 later, a whole step up
    lead = parts["parts"]["lead"]["notes"]
    second = [n for n in lead if n[0] >= 2 * 4 * 960]
    assert second and second[0][2] == lead[0][2] + 2


def test_a_clip_deleted_in_the_overrides_is_silent(song_path):
    track = _daw_tracks(song_path)["bass"]
    first = track.clips()[0]
    state = SongState.beside(song_path)
    overrides = state.load_overrides()
    overrides.clips[first.key.data] = {"deleted": True}
    state.save_overrides(overrides)

    bass = compile_parts(song_path)["parts"]["bass"]["notes"]
    assert bass and all(n[0] >= first.start.value.data + first.length.value.data for n in bass)


def test_a_song_that_stops_compiling_keeps_playing(song_path):
    live = LiveSong(song_path)
    first = live.current()
    assert first["error"] is None and first["version"] == 1

    song_path.write_text(SONG.replace('a.chart("Dm9 | A7")', 'a.chart("Dm9 | A7"'))
    _touch(song_path, 2)
    broken = live.current()
    assert broken["error"] and "SyntaxError" in broken["error"]
    assert broken["version"] == 1 and broken["song"] == first["song"]
    assert broken["stamp"] != first["stamp"]

    song_path.write_text(SONG.replace("transpose=2", "transpose=5"))
    _touch(song_path, 4)
    fixed = live.current()
    assert fixed["error"] is None and fixed["version"] == 2
    assert fixed["song"] != first["song"]


def test_the_companion_answers_a_plugin(song_path):
    handler = type("Handler", (_Handler,), {"companion": Companion(song_path, None)})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/live/part?name=bass") as response:
            part = json.load(response)
        with urllib.request.urlopen(f"{base}/live/stamp") as response:
            stamp = json.load(response)["stamp"]
    finally:
        server.shutdown()

    assert part["parts"] == ["bass", "lead"] and part["name"] == "bass"
    assert part["ppq"] == 960 and part["error"] is None and part["stamp"] == stamp
    assert part["part"]["role"] == "bass" and len(part["part"]["notes"]) == 16


def test_events_place_overlapping_notes_at_their_own_times(tmp_path):
    path = tmp_path / "events_song.py"
    path.write_text(
        """
from pypulang import *

with piece(tempo=96, key="A minor", title="events") as song:
    a = song.section("a", bars=2)
    a.track("keys").events([(0, 1/2, 57, 80), (1/96, 1/2, 60, 72), (3/8, 1/4, 64)])
    song.form([a])
"""
    )
    notes = compile_parts(path)["parts"]["keys"]["notes"]
    # A rolled chord: the second note 40 ticks after the first, both held two beats;
    # the third, with no velocity, plays at the track's own
    assert [n[:3] for n in notes] == [[0, 1920, 57], [40, 1920, 60], [1440, 960, 64]]
    assert notes[0][3] == 80 and notes[1][3] == 72


def test_a_build_names_its_song_and_files_not_just_a_count(song_path, tmp_path):
    # A plugin that outlives one server must not take another song's first compile for
    # the one it already plays: both servers would call theirs compile 1
    other = tmp_path / "other_song.py"
    other.write_text(SONG.replace("transpose=2", "transpose=7"))
    first, second = LiveSong(song_path).current(), LiveSong(other).current()
    assert first["version"] == second["version"] == 1
    assert first["build"] != second["build"]

    # A compile that fails keeps the build of the last one that worked
    live = LiveSong(song_path)
    good = live.current()["build"]
    song_path.write_text("this is not python")
    _touch(song_path, 2)
    assert live.current()["build"] == good


def test_a_song_saved_again_unchanged_is_the_same_build(song_path):
    # A checkout or an editor can write the song again without changing it: a part printed
    # from it is still the song's, so the build must not move
    live = LiveSong(song_path)
    first = live.current()
    song_path.write_text(song_path.read_text())
    _touch(song_path, 2)
    again = live.current()
    assert again["stamp"] != first["stamp"] and again["build"] == first["build"]
    assert LiveSong(song_path).current()["build"] == first["build"]  # and across servers


def test_an_empty_overrides_file_is_no_overrides_file(song_path):
    live = LiveSong(song_path)
    without = live.current()["build"]
    state = SongState.beside(song_path)
    state.save_overrides(state.load_overrides())  # written, with nothing in it
    assert LiveSong(song_path).current()["build"] == without
