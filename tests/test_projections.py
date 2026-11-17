"""
The edit-and-hear loop (docs/projections.md): the song as every player reads it, what
each save changed, the session players share, and `pulang play`.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

from pypulang import Role, piece
from pypulang.cli import _play_request
from pypulang.compiler import compile_piece, parse_ir, print_ir
from pypulang.compiler.dialects import intent
from pypulang.live import LiveSong, changes, compile_parts, merge, summary
from pypulang.serve import make_server
from pypulang.session import Session, bar_span, describe, resolve

BAR = 4 * 960

SONG = """
from pypulang import *

with piece(tempo=120, key="C major", title="loop") as song:
    a = song.section("verse", bars=4)
    a.chart("C | F | G | C")
    a.track("lead", role=Role.MELODY).line("c5/4 d5 e5 f5 | g5/1 | e5/2 d5 | c5/1")
    a.track("bass", role=Role.BASS).pattern(root_quarters)
    d = song.section("drop", bars=8, tempo=140)
    d.chart("Am | F | C | G")
    d.mark("hook", bars=(5, 8)).phrases(2)
    d.track("lead", role=Role.MELODY).line("a5/1 | f5/1 | e5/1 | d5/1")
    d.track("bass", role=Role.BASS).pattern(root_quarters)
    song.form([a, d, a])
"""


@pytest.fixture
def song_path(tmp_path):
    path = tmp_path / "loop_song.py"
    path.write_text(SONG)
    return path


def _touch(path, seconds):
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + seconds))


# -- the contract ----------------------------------------------------------------------


def test_the_song_says_where_its_places_are(song_path):
    song = compile_parts(song_path)
    assert [f["tag"] for f in song["form"]] == ["verse#1", "drop#1", "verse#2"]
    verse, drop, again = song["form"]
    assert (verse["start"], verse["end"], verse["bars"], verse["firstBar"]) == (0, 4 * BAR, 4, 1)
    assert (drop["start"], drop["end"], drop["firstBar"]) == (4 * BAR, 12 * BAR, 5)
    assert again["number"] == 2 and again["start"] == 12 * BAR
    assert song["bars"] == [i * BAR for i in range(16)] and song["end"] == 16 * BAR

    # Marks in ticks; phrases as written (twos) in the drop, in fours elsewhere
    assert drop["marks"] == [
        {"name": "hook", "first": 5, "last": 8, "from": 8 * BAR, "to": 12 * BAR}
    ]
    assert drop["phrases"] == [4 * BAR, 6 * BAR, 8 * BAR, 10 * BAR]
    assert verse["phrases"] == [0] and song["phrases"][:2] == [0, 4 * BAR]

    # The tempo map: the drop is faster, and the verse after it is back a tempo
    assert song["tempo"][0] == [0, 120.0]
    assert [4 * BAR, 140.0] in song["tempo"] and [12 * BAR, 120.0] in song["tempo"]
    assert song["meters"] == [[0, 4, 4]]


def test_a_part_changed_in_one_bar_is_named_with_that_bar(song_path):
    before = compile_parts(song_path)
    song_path.write_text(SONG.replace("e5/2 d5 | c5/1", "e5/2 b4 | c5/1"))
    after = compile_parts(song_path)
    found = changes(before, after)
    # The verse is played twice, so its third bar changed at bars 3 and 15
    assert found == [{"part": "lead", "bars": [[3, 3], [15, 15]], "from": 2 * BAR, "to": 15 * BAR}]
    assert summary(found) == "lead bars 3, 15"
    assert changes(before, before) == []
    assert summary([]) == "nothing sounds different"


def test_a_part_added_counts_over_every_bar_it_plays(song_path):
    before = compile_parts(song_path)
    song_path.write_text(
        SONG.replace("    song.form", '    d.track("pad").line("a4/1")\n    song.form')
    )
    found = changes(before, compile_parts(song_path))
    assert found == [{"part": "pad", "bars": [[5, 5]], "from": 4 * BAR, "to": 5 * BAR}]


def test_changes_from_several_saves_are_joined():
    a = [{"part": "lead", "bars": [[3, 4]], "from": 100, "to": 200}]
    b = [
        {"part": "lead", "bars": [[5, 5], [9, 9]], "from": 300, "to": 500},
        {"part": "bass", "bars": [[1, 1]], "from": 0, "to": 50},
    ]
    assert merge([a, b]) == [
        {"part": "bass", "bars": [[1, 1]], "from": 0, "to": 50},
        {"part": "lead", "bars": [[3, 5], [9, 9]], "from": 100, "to": 500},
    ]


def test_a_player_a_version_behind_is_told_what_changed(song_path):
    live = LiveSong(song_path)
    first = live.current(since=0)
    assert first["version"] == 1 and first["changes"] is None  # nothing to compare with
    song_path.write_text(SONG.replace("a5/1 | f5/1", "a5/1 | g5/1"))
    _touch(song_path, 2)
    second = live.current(since=1)
    assert second["version"] == 2
    assert second["changes"] == [{"part": "lead", "bars": [[6, 6]], "from": 5 * BAR, "to": 6 * BAR}]
    assert second["summary"] == "lead bar 6"
    assert live.current(since=2)["changes"] == []


def test_waiting_ends_when_the_song_or_the_session_changes(song_path):
    live = LiveSong(song_path)
    live.current()
    rev = live.rev()

    began = time.monotonic()
    assert live.wait(rev, timeout=0.2)["rev"] == rev  # nothing happened
    assert time.monotonic() - began >= 0.19

    answer = {}
    waiter = threading.Thread(target=lambda: answer.update(live.wait(rev, timeout=10)))
    waiter.start()
    time.sleep(0.1)
    live.set_session({"loop": [0, BAR]}, by="test")
    waiter.join(5)
    assert answer["rev"] == rev + 1 and answer["session"]["loop"] == [0, BAR]
    assert answer["session"]["by"] == "test"


def test_a_saved_song_is_compiled_without_being_asked(song_path):
    live = LiveSong(song_path)
    live.current()
    live.watch(interval=0.02)
    rev = live.rev()
    song_path.write_text(SONG.replace("tempo=140", "tempo=150"))
    _touch(song_path, 2)
    answer = live.wait(rev, timeout=20)
    assert answer["version"] == 2 and answer["error"] is None


# -- the session -----------------------------------------------------------------------


def test_the_session_is_kept_beside_the_song_not_in_it(song_path):
    folder = song_path.with_name("loop_song.pulang")
    session = Session(folder)
    state = session.update({"loop": [BAR, 3 * BAR], "swap": "phrase", "solo": ["lead"]}, "page")
    assert state["loop"] == [BAR, 3 * BAR] and state["swap"] == "phrase" and state["rev"] == 1
    session.update({"playing": True, "cue": True, "at": BAR, "until": 2 * BAR})
    assert session.get()["cue"] == 1 and session.get()["until"] == 2 * BAR
    session.update({"cue": True, "at": 0})
    assert session.get()["until"] is None  # a stretch played once lasts until the next cue

    again = Session(folder)  # reopened where it was left, but not playing
    assert again.get()["loop"] == [BAR, 3 * BAR] and again.get()["solo"] == ["lead"]
    assert again.get()["playing"] is False and again.get()["at"] == 0
    assert SONG == song_path.read_text()

    with pytest.raises(ValueError):
        session.update({"swap": "sometime"})
    with pytest.raises(ValueError):
        session.update({"loop": [BAR, BAR]})


def test_sketch_sounds_are_kept_per_part(song_path):
    session = Session(song_path.with_name("loop_song.pulang"))
    assert session.sketch() == {}
    assert session.set_sketch("lead", "bell") == {"lead": "bell"}
    assert Session(session.directory).sketch() == {"lead": "bell"}
    assert session.set_sketch("lead", None) == {}
    with pytest.raises(ValueError):
        session.set_sketch("lead", "theremin")


def test_stretches_are_named_as_the_song_names_its_places(song_path):
    song = compile_parts(song_path)
    assert resolve("5-8", song) == (4 * BAR, 8 * BAR)
    assert resolve("3", song) == (2 * BAR, 3 * BAR)
    assert resolve("drop", song) == (4 * BAR, 12 * BAR)
    assert resolve("verse#2", song) == (12 * BAR, 16 * BAR)
    assert resolve("drop:hook", song) == (8 * BAR, 12 * BAR)
    assert resolve("drop#1:hook", song) == (8 * BAR, 12 * BAR)
    assert describe(song, 8 * BAR, 12 * BAR) == "bars 9-12"
    assert describe(song, 2 * BAR, 3 * BAR) == "bar 3"
    assert bar_span(song, 16, 16) == (15 * BAR, 16 * BAR)
    for wrong, said in [
        ("chorus", "no section 'chorus'"),
        ("verse#3", r"played 2 time\(s\)"),
        ("drop:outro", "no mark 'outro'"),
        ("15-20", "bars 1 to 16"),
    ]:
        with pytest.raises(ValueError, match=said):
            resolve(wrong, song)


# -- the hub ---------------------------------------------------------------------------


@pytest.fixture
def hub(song_path):
    server = make_server(song_path, None, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _post(url, body):
    request = urllib.request.Request(
        url, json.dumps(body).encode(), {"content-type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_the_hub_serves_the_song_the_session_and_the_player(hub):
    status, body = _get(f"{hub}/live/watch?rev=-1&id=page1")
    first = json.loads(body)
    assert status == 200 and first["session"]["swap"] == "bar"
    song = json.loads(_get(f"{hub}/live/song?since=0")[1])
    assert song["version"] >= 1 and song["song"]["form"][1]["tag"] == "drop#1"

    assert json.loads(_get(f"{hub}/live/resolve?spec=drop:hook")[1]) == {
        "from": 8 * BAR,
        "to": 12 * BAR,
        "bars": "bars 9-12",
    }
    assert "no section" in json.loads(_get(f"{hub}/live/resolve?spec=coda")[1])["error"]

    status, state = _post(f"{hub}/live/session", {"by": "cli", "loop": [0, BAR], "cue": True})
    assert status == 200 and state["loop"] == [0, BAR] and state["by"] == "cli"
    assert _post(f"{hub}/live/session", {"swap": "never"})[0] == 400
    assert _post(f"{hub}/live/sketch", {"part": "bass", "sound": "sub"}) == (
        200,
        {"parts": {"bass": "sub"}},
    )
    assert json.loads(_get(f"{hub}/live/sketch")[1])["parts"] == {"bass": "sub"}

    status, script = _get(f"{hub}/web/sketch.js")
    assert status == 200 and b"class Player" in script
    assert _get(f"{hub}/web/../serve.py")[0] == 404
    assert _get(f"{hub}/web/compose.html")[0] == 404  # scripts and styles only
    health = json.loads(_get(f"{hub}/health")[1])
    assert health["listeners"] == 1  # the page that asked /live/watch above


def _args(**given):
    defaults = {
        "stop": False,
        "loop": None,
        "bars": None,
        "from_": None,
        "swap": None,
        "solo": None,
        "mute": None,
    }
    return argparse.Namespace(**{**defaults, **given})


def test_pulang_play_asks_the_session_for_what_was_named(song_path):
    song = compile_parts(song_path)
    assert _play_request(_args(loop="drop:hook"), song) == (
        {"playing": True, "cue": True, "loop": [8 * BAR, 12 * BAR], "at": 8 * BAR},
        "Looping drop:hook (bars 9-12)",
    )
    changes_, said = _play_request(_args(bars="1-2"), song)
    assert (
        changes_["loop"] is None
        and changes_["until"] == 2 * BAR
        and said == "Playing bars 1-2 once"
    )
    changes_, said = _play_request(_args(bars="1-2", loop=True), song)
    assert changes_["loop"] == [0, 2 * BAR] and said == "Looping bars 1-2"
    changes_, said = _play_request(_args(from_="drop"), song)
    assert changes_["at"] == 4 * BAR and changes_["loop"] is None
    changes_, said = _play_request(_args(loop=True), song)
    assert changes_["loop"] == [0, 16 * BAR]
    changes_, said = _play_request(_args(solo="lead", swap="phrase"), song)
    assert changes_["solo"] == ["lead"] and changes_["swap"] == "phrase"
    assert _play_request(_args(stop=True), song) == ({"playing": False}, "Stopped")
    with pytest.raises(ValueError, match="no part"):
        _play_request(_args(mute="drums"), song)


# -- marks and phrases in the language -------------------------------------------------


def test_marks_and_phrases_are_written_in_the_song_and_kept_in_the_ir():
    with piece(tempo=120, key="C major") as p:
        drop = p.section("drop", bars=8)
        drop.chart("C | F")
        drop.mark("hook", bars=(1, 4)).mark("tag", 8).phrases(4, 2)
        drop.track("bass", role=Role.BASS).pattern("root_quarters")
        up = drop.transform("drop_up", transpose=2)
        p.form([drop, up])
    module = compile_piece(p.to_ir(), until="intent").stages["intent"]
    text = print_ir(module)
    sections = [op for op in parse_ir(text).walk() if isinstance(op, intent.SectionOp)]
    for section in sections:  # a section made from another keeps its places
        assert section.mark_list() == {"hook": (1, 4), "tag": (8, 8)}
        assert section.phrase_list() == [4, 2]


def test_a_mark_must_fit_its_section():
    with piece(tempo=120, key="C major") as p:
        verse = p.section("verse", bars=4)
        with pytest.raises(ValueError, match="does not fit"):
            verse.mark("late", bars=(3, 6))
        with pytest.raises(ValueError, match="':' or '#'"):
            verse.mark("a:b", bars=1)
        with pytest.raises(ValueError, match="whole bars"):
            verse.phrases(0)
