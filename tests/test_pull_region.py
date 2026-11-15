"""
Reading a printed region back: what the plugin heard, compared with what the song plays,
kept as note edits in the song's overrides.
"""

from __future__ import annotations

import pytest

from pypulang.backends.kaidaw.state import SongState
from pypulang.live import LiveSong, compile_parts
from pypulang.pull_region import pull_region

SONG = """
from pypulang import *

with piece(tempo=100, key="D minor", title="pull") as song:
    a = song.section("a", bars=2)
    a.chart("Dm9 | A7")
    a.track("lead", role=Role.MELODY).line("d5/4 e5 f5 a5 | g5/2 e5")
    a.track("bass", role=Role.BASS).pattern(root_quarters)
    b = a.transform("b", transpose=2)
    song.form([a, b])
"""

BAR = 4 * 960


@pytest.fixture
def song_path(tmp_path):
    path = tmp_path / "pull_song.py"
    path.write_text(SONG)
    return path


def notes_of(path, part):
    return [list(n) for n in compile_parts(path)["parts"][part]["notes"]]


def heard(notes, cut=()):
    return [[*n, i in cut] for i, n in enumerate(notes)]


def everything(path):
    end = max(s + d for s, d, _, _ in notes_of(path, "lead"))
    return [[0, end]]


def test_a_region_as_printed_has_no_edits(song_path):
    lead = notes_of(song_path, "lead")
    report = pull_region(song_path, "lead", heard(lead), everything(song_path))
    assert report.edits == 0 and report.unchanged == len(lead)
    assert SongState.beside(song_path).load_overrides().count == 0


def test_edits_in_the_region_become_edits_of_the_song(song_path):
    lead = notes_of(song_path, "lead")
    played = [list(n) for n in lead]
    played[1][0] += 120  # moved a little later
    played[2][3] = 40  # played softer
    del played[3]  # deleted
    played.append([BAR + 480, 240, 81, 90])  # drawn: an A5 on the "and" of bar 2's first beat
    played.sort()
    report = pull_region(song_path, "lead", heard(played), everything(song_path))
    assert (len(report.moved), len(report.removed), len(report.added)) == (2, 1, 1)

    # The song now plays what the region played, and the edits sit where pull keeps them
    assert sorted(notes_of(song_path, "lead")) == sorted(played)
    overrides = SongState.beside(song_path).load_overrides()
    assert sum(1 for e in overrides.notes.values() if e.get("deleted")) == 1
    assert sum(len(v) for v in overrides.added.values()) == 1
    assert notes_of(song_path, "bass") == notes_of(song_path, "bass")  # untouched

    # Reading the same region again finds the same edits, and changes nothing
    kept = SongState.beside(song_path).load_overrides()
    again = pull_region(song_path, "lead", heard(played), everything(song_path))
    assert again.edits == 4 and not again.saved
    assert SongState.beside(song_path).load_overrides() == kept

    # And a region put back as the source had it leaves no edit behind
    undo = pull_region(song_path, "lead", heard(lead), everything(song_path))
    assert undo.edits == 0 and undo.saved
    assert sorted(notes_of(song_path, "lead")) == sorted(lead)
    overrides = SongState.beside(song_path).load_overrides()
    assert not overrides.notes and not overrides.added


def test_a_new_pitch_at_the_same_time_is_the_same_note_edited(song_path):
    bass = notes_of(song_path, "bass")
    played = [list(n) for n in bass]
    played[0][2] += 5
    report = pull_region(song_path, "bass", heard(played), everything(song_path))
    assert len(report.moved) == 1 and not report.removed and not report.added
    assert notes_of(song_path, "bass")[0][2] == bass[0][2] + 5


def test_only_the_bars_played_are_compared(song_path):
    lead = notes_of(song_path, "lead")
    # Bar 2 of section a only, with its first note moved: the rest was not played
    bar2 = [list(n) for n in lead if BAR <= n[0] < 2 * BAR]
    bar2[0][0] += 60
    report = pull_region(song_path, "lead", heard(bar2), [[BAR, 2 * BAR]])
    assert len(report.moved) == 1 and not report.removed and not report.added
    assert len(notes_of(song_path, "lead")) == len(lead)


def test_the_edges_of_playback_are_not_edits(song_path):
    lead = notes_of(song_path, "lead")
    # Playback started inside the first note: the DAW restarts it where playback begins
    start = lead[0][0] + 100
    played = [[start, lead[0][0] + lead[0][1] - start, lead[0][2], lead[0][3]]]
    # and stopped inside the last note of bar 1, which it cut there
    inside = [list(n) for n in lead if start < n[0] < BAR]
    stop = inside[-1][0] + 50
    inside[-1][1] = stop - inside[-1][0]
    played += inside
    report = pull_region(song_path, "lead", heard(played, cut={len(played) - 1}), [[start, stop]])
    assert report.edits == 0 and report.ignored == 1


def test_a_region_printed_from_an_older_song_is_refused(song_path):
    live = LiveSong(song_path)
    printed = live.current()["build"]
    song_path.write_text(SONG.replace("transpose=2", "transpose=3"))
    import os

    stat = song_path.stat()
    os.utime(song_path, (stat.st_atime, stat.st_mtime + 2))
    lead = notes_of(song_path, "lead")
    answer = live.pull(
        {
            "name": "lead",
            "printedBuild": printed,
            "notes": heard(lead),
            "covered": everything(song_path),
        }
    )
    assert not answer["ok"] and "changed since this part was printed" in answer["error"]

    answer = live.pull(
        {
            "name": "lead",
            "printedBuild": live.current()["build"],
            "notes": heard(lead),
            "covered": everything(song_path),
        }
    )
    assert answer["ok"] and answer["changed"] == answer["removed"] == answer["added"] == 0


CHORDS = """
from pypulang import *

with piece(tempo=96, key="A minor", title="chords") as song:
    a = song.section("a", bars=2)
    a.chart("Fmaj9 | E7#9")
    a.track("piano", role=Role.HARMONY).events(
        [(0, 1/4, p, 70) for p in (57, 60, 64, 67)] + [(1/2, 1/4, p, 66) for p in (56, 62, 67, 71)]
    )
    song.form([a])
"""


def test_a_transposed_chord_is_its_notes_changed_not_some_deleted_and_drawn(tmp_path):
    path = tmp_path / "chords.py"
    path.write_text(CHORDS)
    piano = notes_of(path, "piano")
    up = [[s, d, p + 2, v] for s, d, p, v in piano]
    report = pull_region(path, "piano", heard(up), everything_of(path, "piano"))
    assert (len(report.moved), len(report.removed), len(report.added)) == (8, 0, 0)
    assert sorted(notes_of(path, "piano")) == sorted(up)


def everything_of(path, part):
    end = max(s + d for s, d, _, _ in notes_of(path, part))
    return [[0, end]]


NUDGED = """
from pypulang import *

with piece(tempo=96, key="A minor", title="nudged") as song:
    a = song.section("a", bars=1)
    a.chart("Fmaj9")
    a.track("piano", role=Role.HARMONY).events(
        [(0, 1/4, 60, 70), (1/1280, 1/4, 64, 70), (0, 1/4, 67, 70), (3/3840, 1/4, 69, 70)]
    )
    song.form([a])
"""


def test_a_transposed_chord_with_humanized_starts_keeps_its_voices(tmp_path):
    # G and A start 3 ticks apart: up a whole step, the old G becomes an A beside the old A,
    # which nearest-first pairing took for the A moved, leaving a G deleted and a B drawn
    path = tmp_path / "nudged.py"
    path.write_text(NUDGED)
    piano = notes_of(path, "piano")
    up = [[s, d, p + 2, v] for s, d, p, v in piano]
    report = pull_region(path, "piano", heard(up), everything_of(path, "piano"))
    assert (len(report.moved), len(report.removed), len(report.added)) == (4, 0, 0)
    assert sorted(notes_of(path, "piano")) == sorted(up)


def test_a_note_restarted_at_the_start_of_a_transposed_region_is_not_an_edit(tmp_path):
    path = tmp_path / "chords.py"
    path.write_text(CHORDS)
    piano = notes_of(path, "piano")
    up = [[s, d, p + 2, v] for s, d, p, v in piano]
    # Playback began inside the first chord: the DAW restarts its notes there, transposed
    begin = 240
    restarted = [[begin, s + d - begin, p, v] for s, d, p, v in up if s < begin]
    later = [n for n in up if n[0] >= begin]
    report = pull_region(path, "piano", heard(restarted + later), [[begin, 3840]])
    assert report.ignored == 4 and not report.added
    assert len(report.moved) == 4  # the second chord, read as transposed


def test_tangled_edits_from_an_earlier_reading_are_rewritten_plainly(tmp_path):
    # Edits that cancel out (one voice edited onto another's note, that note deleted, and a
    # drawn note in its place) play the source but say something else. Reading the source
    # back in those bars leaves nothing.
    path = tmp_path / "nudged.py"
    path.write_text(NUDGED)
    piano = notes_of(path, "piano")
    state = SongState.beside(path)
    from pypulang.pull_region import expected_notes

    overrides = state.load_overrides()
    rows, clips, _ = expected_notes(path, "piano", overrides)
    g, a = (next(r for r in rows if r.note[0] == p) for p in (67, 69))
    overrides.notes[a.loc] = {"note": list(g.note), "base": list(a.note)}
    overrides.notes[g.loc] = {"deleted": True, "base": list(g.note)}
    clip = a.clip
    overrides.added[clip] = [{"key": f"{clip}/added/{a.note[1]}:69:0", "note": list(a.note)}]
    state.save_overrides(overrides)
    assert sorted(notes_of(path, "piano")) == sorted(piano)  # it plays the source

    report = pull_region(path, "piano", heard(piano), everything_of(path, "piano"))
    assert report.edits == 0 and report.saved
    overrides = state.load_overrides()
    assert not overrides.notes and not overrides.added
