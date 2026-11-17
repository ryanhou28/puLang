"""
`pulang serve`: the song's IR beside kaiDAW, and edits at every level.

kaiDAW shows this page in its source panel, passing the selected clip and notes.
It has three views. The song: every section's chart, tempo and parts, the motifs
and the mix, each an input, with the line of the song that set it. The
selection: what produced the selected notes, level by level, with the edits each
level can take, and the hand edits made in kaiDAW read as the higher edits they
might mean. The changes: the edits kept beside the song, the variations to
pick from, and folding the edits into the song's source.

It also serves the compose view, kaiDAW's full-screen mode for writing above the
notes: a page at /compose that asks for the song as JSON, previews an edit before
it is kept, and flips between before and after once it is (see `pypulang.compose`).
Opened in a plain browser, the same page plays the song itself with the sketch
player (web/sketch.js): loop a stretch, save the song in an editor, and hear the
change on the next pass (docs/projections.md).

For players it is the hub: /live/song is the compiled song every player reads,
/live/watch says when it or the session changed, /live/session is the listening
state (loop, play from, solo, mute, where edits land), and /live/sketch the sketch
player's sounds. The song is compiled as soon as it is saved.

An edit is kept in the song's overrides at the level it was made, then the song is
recompiled and pushed, so kaiDAW shows the result a moment later. Nothing here is
part of kaiDAW's protocol: kaiDAW passes ids and shows a page, and the music stays
on this side (kaiDAW blueprint §3.10).
"""

from __future__ import annotations

import html
import json
import threading
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from pypulang import lift
from pypulang.ask import Agent
from pypulang.backends.kaidaw import KaidawClient, KaidawError, SongState, pull, push
from pypulang.compiler.edits import Edit, current_value, plain
from pypulang.compiler.passes.voice_lead import parse_spec
from pypulang.compiler.pipeline import CompileResult
from pypulang.compiler.spelling import midi_of, spell
from pypulang.compose import ADDED, Snapshot, compare, motif_text, phrase_op
from pypulang.context_patterns import CONTEXT_PATTERNS
from pypulang.harmony import parse_chart, parse_chord_symbol
from pypulang.inspector import ClipView, Model, NoteChain
from pypulang.ir.intent import Key
from pypulang.live import LiveSong
from pypulang.motifs import parse_motif, parse_phrase
from pypulang.panel import Lines, agent_html, fold_html, runs_html, song_html
from pypulang.patterns import PATTERN_REGISTRY
from pypulang.session import SKETCH_SOUNDS, describe, resolve
from pypulang.songfile import load_song
from pypulang.variations import SOURCE, sites, song_edits

DEFAULT_LISTEN = 8950


class Companion:
    """One song, compiled on demand, and the edits made through the page."""

    def __init__(self, song_path: str | Path, client: KaidawClient | None):
        self.path = Path(song_path)
        self.state = SongState.beside(self.path)
        self.client = client
        self.guard = threading.RLock()
        self.message = ""
        self._stamp: tuple[float, ...] | None = None
        self._model: Model | None = None
        self._lines: Lines | None = None
        self._title = ""
        self.suggestions: dict[str, list[lift.Suggestion]] = {}
        # Readings and the fold preview are slow, so each is kept until the files change
        self._read_at: dict[str, tuple[float, ...]] = {}
        self._folding: tuple[tuple[float, ...], str] | None = None
        self.agent = Agent(self.path, on_done=self._agent_done)
        # Compiles for the compose view, by the song file's time and the edits applied
        self._compiled: OrderedDict[tuple[Any, ...], CompileResult] = OrderedDict()
        self._running: dict[tuple[Any, ...], threading.Event] = {}
        self._cache_lock = threading.Lock()
        self._generation = 0  # previews made, so a background compile can tell it is stale
        # The overrides file before and after the last edit applied from the compose view
        self._ab: dict[str, Any] | None = None
        # The song as players play it (see pypulang/live.py), compiled through the same
        # cache as the compose view, so a save is compiled once for both
        self.live = LiveSong(self.path, compile=lambda: self._compile(self._saved_edits(), "daw"))

    def _files_stamp(self) -> tuple[float, ...]:
        files = [
            self.path,
            self.state.directory / "overrides.json",
            self.state.directory / "lock.json",
        ]
        return tuple(f.stat().st_mtime if f.exists() else 0.0 for f in files)

    def model(self) -> Model:
        with self.guard:
            stamp = self._files_stamp()
            if self._model is None or stamp != self._stamp:
                song = load_song(self.path)
                result = song.compile(keep_trace=True)
                self._title = self.path.stem
                self._model = Model(result, self.state.load_lock(), self.state.load_overrides())
                self._lines = Lines(song.builder, self.path)
                self._stamp = stamp
            return self._model

    # -- edits --------------------------------------------------------------------------

    def edit(self, level: str, target: str, field: str, text: str) -> str:
        with self.guard:
            model = self.model()
            overrides = self.state.load_overrides()
            edit = Edit(level, target, field, None)
            edit.value = self._parse(model, edit, text)
            existing = {e.key: e for e in overrides.edit_list()}
            if edit.key in existing:
                edit.base = existing[edit.key].base
            else:
                edit.base = self._base(model, edit)
            if edit.value == edit.base:
                overrides.drop_edit(edit.key)
                note = f"{edit.key} is back to what the source says"
            else:
                overrides.put_edit(edit)
                note = f"{edit.key}: {edit.base!r} -> {edit.value!r}"
            self.state.save_overrides(overrides)
            return note + self.push()

    def pick(self, site: str, name: str) -> str:
        with self.guard:
            overrides = self.state.load_overrides()
            overrides.pick(site, name)
            self.state.save_overrides(overrides)
            return f"{site}: {name}" + self.push()

    def drop(self, key: str) -> str:
        with self.guard:
            overrides = self.state.load_overrides()
            if not overrides.drop_edit(key):
                return f"no edit {key}"
            self.state.save_overrides(overrides)
            return f"dropped {key}" + self.push()

    def readings(self, clip_key: str, back: str) -> str:
        """
        Capture the hand edits made in kaiDAW, then read the selected clip's as the
        higher edits they might mean: what the selection view shows as soon as a
        clip with hand edits is selected.
        """
        with self.guard:
            if self.client is not None:
                try:
                    pull(self.client, self.state)
                except KaidawError as error:
                    return f'<p class="dim">Could not read kaiDAW: {_e(error)}</p>'
            model = self.model()
            view = model.clip(model.lock.clips.get(clip_key, {}).get("id", ""))
            edited = [loc for loc in model.overrides.notes if loc.startswith(clip_key + "/")]
            if view is None or not edited:
                return (
                    '<p class="dim">No hand edits in this clip. Notes moved, drawn or deleted '
                    "in kaiDAW are read here when the clip is selected.</p>"
                )
            if self._read_at.get(clip_key) != self._stamp:
                self.suggestions[clip_key] = lift.suggest(load_song(self.path), model, clip_key)
                self._read_at[clip_key] = self._stamp
            return "\n".join(_lift_html(view, model, self.suggestions[clip_key], back))

    def fold_preview(self, back: str) -> str:
        """What folding would write, computed once per change of the song's files."""
        from pypulang.fold import fold

        stamp = self._files_stamp()
        if self._folding is None or self._folding[0] != stamp:
            try:
                result = fold(self.path, write=False)
            except ValueError as error:
                return f'<p class="dim">{_e(error)}</p>'
            self._folding = (stamp, fold_html(result, self.path.name, back))
        return self._folding[1]

    def ask(self, prompt: str, mode: str) -> str:
        run = self.agent.ask(prompt, mode)
        return f"Asked the agent: {run.prompt}"

    def _agent_done(self, run: Any) -> None:
        """A finished request: the song may have changed under the page."""
        with self.guard:
            self._stamp = None
            if run.edited:
                self.message = f"The agent changed {len(run.edited)} thing(s)" + self.push()
            elif run.proposed:
                self.message = f"The agent proposed {len(run.proposed)} alternative(s) to pick from"
            else:
                self.message = f"The agent {run.status}: {run.prompt}"

    def runs(self, back: str) -> str:
        return runs_html(self.agent.runs, self.state.load_overrides().choices, back)

    def fold(self) -> str:
        from pypulang.fold import fold

        with self.guard:
            result = fold(self.path)
            self._stamp = None
            note = f"Wrote {len(result.folded)} edit(s) into {self.path.name}"
            if result.kept:
                note += f"; {len(result.kept)} stay beside it"
            return note + self.push()

    def accept(self, clip_key: str, index: int) -> str:
        with self.guard:
            suggestion = self.suggestions.get(clip_key, [])[index]
            overrides = lift.accept(load_song(self.path), self.state.load_overrides(), suggestion)
            self.state.save_overrides(overrides)
            self.suggestions.pop(clip_key, None)
            self._read_at.pop(clip_key, None)
            return f"kept {suggestion.id}" + self.push()

    def push(self) -> str:
        """Recompile and send the difference to kaiDAW, if there is one."""
        if self.client is None:
            return " (no kaiDAW connected: run with --port to push)"
        song = load_song(self.path)
        result = song.compile()
        try:
            report = push(result.daw, self.client, self.state)
        except KaidawError as error:
            return f" — push failed: {error}"
        self._stamp = None
        return f" — pushed: {report.summary().splitlines()[0]}"

    @staticmethod
    def _parse(model: Model, edit: Edit, text: str) -> Any:
        text = text.strip()
        if edit.field == "chord":
            parse_chord_symbol(text, Key("C", "major"))  # the symbol must read; its key comes later
            return text
        if edit.field == "voicing":
            if text:
                parse_spec(text)
            return text or None
        if edit.field in ("octave", "velocity"):
            return int(text)
        if edit.field == "muted":
            return text.lower() in ("1", "on", "true", "yes")
        if edit.field == "melody":
            parse_phrase(text)
            return text
        if edit.field in ("tempo", "volume", "pan"):
            return float(text) if text else None
        if edit.field == "chart":
            parse_chart(text, Key("C", "major"))  # the symbols must read; the key comes later
            return text
        if edit.field == "notes":
            parse_motif(text)
            return text
        if edit.field == "pattern":
            kind, _, params = text.partition(" ")
            if kind not in PATTERN_REGISTRY and kind not in CONTEXT_PATTERNS:
                raise ValueError(f"no pattern {kind!r}")
            return {"kind": kind, "params": json.loads(params) if params.strip() else {}}
        if edit.field == "pitches":
            slot = next(
                (s for t in model.voiced.parts() for s in t.slots() if _slot_key(s) == edit.target),
                None,
            )
            octave = slot.octave.value.data if slot is not None else 0
            names = text.replace(",", " ").split()
            return [(int(n) if n.isdigit() else midi_of(n)) - 12 * octave for n in names]
        raise ValueError(f"cannot edit {edit.field!r}")

    @staticmethod
    def _base(model: Model, edit: Edit) -> Any:
        if edit.level == "intent":
            return current_value(model.result.stages["intent"], edit)[1]
        if edit.field == "chord":
            name, _, rest = edit.target.partition("/")
            section, _, occurrence = name.partition("#")
            where = rest.removeprefix("harmony@")
            return next(
                (c.symbol for c in model.chords(section, int(occurrence)) if c.position == where),
                None,
            )
        slot = next(
            (s for t in model.voiced.parts() for s in t.slots() if _slot_key(s) == edit.target),
            None,
        )
        return slot.pitch_list() if slot is not None else None

    # -- the compose view -----------------------------------------------------------------

    def _compile(self, edits: list[Edit], until: str) -> CompileResult:
        """
        A compile of the song with these edits, kept while the song file is unchanged.

        Safe from any thread: a compile already running for the same song, edits and
        stage is waited for rather than started again, which is how keeping an edit
        picks up the compile begun in the background while its preview was looked at.
        """
        stamp = self.path.stat().st_mtime
        names = json.dumps([[e.key, plain(e.value)] for e in edits], default=str)
        stages = ("daw", until) if until == "score" else (until,)
        while True:
            with self._cache_lock:
                for stage in stages:
                    cached = self._compiled.get((stamp, stage, names))
                    if cached is not None:
                        self._compiled.move_to_end((stamp, stage, names))
                        return cached
                running = next(
                    (
                        self._running[(stamp, s, names)]
                        for s in stages
                        if (stamp, s, names) in self._running
                    ),
                    None,
                )
                if running is None:
                    mine = threading.Event()
                    self._running[(stamp, until, names)] = mine
                    break
            running.wait()  # then look again: it is cached, or it failed and this one runs
        try:
            result = load_song(self.path).compile(until=until, edits=edits)
            with self._cache_lock:
                self._compiled[(stamp, until, names)] = result
                while len(self._compiled) > 10:
                    self._compiled.popitem(last=False)
            return result
        finally:
            with self._cache_lock:
                self._running.pop((stamp, until, names), None)
            mine.set()

    def _quietly(self, edits: list[Edit], until: str) -> None:
        """Compile ahead of need; whoever needs it later will hear about any error."""
        try:
            self._compile(edits, until)
        except Exception:  # noqa: BLE001
            pass

    def _get_ready(self, pending: list[dict[str, Any]]) -> None:
        """
        Compile the song for kaiDAW with these pending edits, in the background, once
        the page has been still for a moment, so keeping them only has to push.
        """
        with self._cache_lock:
            self._generation += 1
            generation = self._generation
        edits = self._with(pending)

        def run() -> None:
            with self._cache_lock:
                if generation != self._generation:
                    return  # another preview came since: that one is what will be kept
            self._quietly(edits, "daw")

        timer = threading.Timer(1.0, run)
        timer.daemon = True
        timer.start()

    def _stamp_now(self) -> list[float]:
        """What the page compares to notice the song or its overrides changing elsewhere."""
        return list(self._files_stamp()[:2])

    def _saved_edits(self) -> list[Edit]:
        return song_edits(self.state.load_overrides())

    def _with(self, pending: list[dict[str, Any]]) -> list[Edit]:
        """The song's edits, with pending ones in place of any at the same place."""
        extra = [Edit("intent", p["target"], p["field"], p["value"]) for p in pending]
        keys = {e.key for e in extra}
        return [e for e in self._saved_edits() if e.key not in keys] + extra

    def _resolve(
        self, change: dict[str, Any], pending: list[dict[str, Any]], now: Snapshot
    ) -> dict[str, Any]:
        """A gesture on the page as the edit it makes: a target, a field, a value."""
        kind = change.get("kind")

        def current(target: str, field: str) -> Any:
            for p in pending:
                if (p["target"], p["field"]) == (target, field):
                    return p["value"]
            return current_value(now.result.stages["intent"], Edit("intent", target, field, None))[
                1
            ]

        if kind == "phrase":
            target = change["target"]
            text = current(target, "melody")
            if not text:
                raise ValueError(f"{target} plays no melody")
            value = phrase_op(text, int(change["index"]), change["op"], change.get("arg"))
            return {"target": target, "field": "melody", "value": value}
        if kind == "motif":
            value = motif_text(change["notes"], change["length"])
            return {"target": f"motif/{change['motif']}", "field": "notes", "value": value}
        if kind == "set":
            edit = Edit("intent", change["target"], change["field"], None)
            value = self._parse(None, edit, str(change["value"]))  # type: ignore[arg-type]
            return {"target": change["target"], "field": change["field"], "value": value}
        raise ValueError(f"no change of kind {kind!r}")

    def compose_view(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        The song, one section and one part's staff, with the pending edits applied,
        and what they change compared with the song as it is kept.
        """
        with self.guard:
            pending = list(body.get("pending") or [])
            saved = Snapshot(self._compile(self._saved_edits(), "score"))
            error = None
            if body.get("change"):
                try:
                    made = self._resolve(body["change"], pending, saved)
                    pending = [
                        p
                        for p in pending
                        if (p["target"], p["field"]) != (made["target"], made["field"])
                    ]
                    _, kept = current_value(
                        saved.result.stages["intent"],
                        Edit("intent", made["target"], made["field"], None),
                    )
                    if made["value"] != kept:
                        made["was"] = kept
                        pending.append(made)
                except (ValueError, KeyError, IndexError) as problem:
                    error = str(problem)
            now = saved
            if pending:
                try:
                    now = Snapshot(self._compile(self._with(pending), "score"))
                except (ValueError, KeyError, IndexError) as problem:
                    error = str(problem)
                    if body.get("change"):  # the change just made broke it: go back to before it
                        pending = list(body.get("pending") or [])
                        now = (
                            Snapshot(self._compile(self._with(pending), "score"))
                            if pending
                            else saved
                        )
                    else:
                        raise
            change = compare(saved, now)
            tag = body.get("tag") or now.occurrences[0].tag
            if tag not in now.by_tag:
                tag = now.occurrences[0].tag
            section = now.section(tag)
            track = body.get("track") or _first_melody(section)
            view: dict[str, Any] = {
                "song": now.song(),
                "section": section,
                "track": track,
                "pending": pending,
                "change": change.json(),
                "ab": self._ab["side"] if self._ab else None,
                "error": error,
                "stamp": self._stamp_now(),
            }
            if track:
                added = change.parts.get((tag, track), ([], []))[0]
                try:
                    staff = now.staff(tag, track, {n.id: ADDED for n in added})
                    view["staff"] = {"svg": staff.svg, "rounded": staff.rounded, "ids": staff.ids}
                except RuntimeError as problem:
                    view["staff"] = {"error": str(problem)}
            if pending:
                self._get_ready(pending)
            return view

    def compose_apply(self, pending: list[dict[str, Any]]) -> dict[str, Any]:
        """Keep the pending edits in the song's overrides and push the result."""
        with self.guard:
            file = self.state.directory / "overrides.json"
            before = file.read_text() if file.exists() else None
            kept_before = self._saved_edits()
            saved = Snapshot(self._compile(kept_before, "score"))
            overrides = self.state.load_overrides()
            existing = {e.key: e for e in overrides.edit_list()}
            for p in pending:
                edit = Edit("intent", p["target"], p["field"], p["value"])
                edit.base = (
                    existing[edit.key].base
                    if edit.key in existing
                    else current_value(saved.result.stages["intent"], edit)[1]
                )
                if edit.value == edit.base:
                    overrides.drop_edit(edit.key)
                else:
                    overrides.put_edit(edit)
            self.state.save_overrides(overrides)
            self._ab = {"before": before, "after": file.read_text(), "side": "after"}
            message = f"kept {len(pending)} edit(s)" + self._push_kept()
            # The first flip back to before should only have to push, too
            threading.Thread(target=self._quietly, args=(kept_before, "daw"), daemon=True).start()
            return {"message": message, "stamp": self._stamp_now()}

    def compose_ab(self, side: str) -> dict[str, Any]:
        """Put the song back as it was before the last edit applied here, or after it."""
        with self.guard:
            if self._ab is None or side not in ("before", "after"):
                return {"message": "nothing to compare"}
            file = self.state.directory / "overrides.json"
            text = self._ab[side]
            if text is None:
                file.unlink(missing_ok=True)
            else:
                file.write_text(text)
            self._ab["side"] = side
            message = side + self._push_kept()
            return {"message": message, "stamp": self._stamp_now()}

    def _push_kept(self) -> str:
        """Push the song with its kept edits, compiling only when this state is new."""
        if self.client is None:
            return " (no kaiDAW connected: run with --port to push)"
        result = self._compile(self._saved_edits(), "daw")
        try:
            report = push(result.daw, self.client, self.state)
        except KaidawError as error:
            return f" — push failed: {error}"
        self._stamp = None
        return f" — pushed: {report.summary().splitlines()[0]}"

    def compose_page(self) -> str:
        return (Path(__file__).parent / "web" / "compose.html").read_text()

    # -- the page -----------------------------------------------------------------------

    def page(self, query: dict[str, str]) -> str:
        model = self.model()
        clip_id = query.get("clipId", "")
        note_ids = [n for n in query.get("noteIds", "").split(",") if n]
        if not clip_id and note_ids:
            loc = model.by_note_id.get(note_ids[0], "")
            entry = model.lock.notes.get(loc)
            clip_id = model.lock.clips.get(entry["clip"], {}).get("id", "") if entry else ""
        view = model.clip(clip_id, note_ids) if clip_id else None
        back = "/inspect?" + urlencode({"clipId": clip_id, "noteIds": ",".join(note_ids)})
        edits = model.overrides.edit_list()
        tabs = {
            "song": (
                "song",
                song_html(model, self._lines, back, view and (view.section, view.track)),
            ),
            "selection": ("selection", self._selection(view, clip_id, model, back)),
            "changes": (
                f"changes ({len(edits)})" if edits else "changes",
                [
                    *_edits_html(model, back),
                    "<h2>Fold into the source</h2>",
                    f'<div data-fragment="/fragment/fold?{urlencode({"back": back})}">'
                    '<p class="dim">Checking what can be written into the source…</p></div>',
                    *_variations_html(model, back),
                ],
            ),
            "agent": (
                "agent ●" if self.agent.running else "agent",
                agent_html(self.agent.available, back),
            ),
        }
        body = [
            f"<header><h1>{_e(self._title)}</h1><nav>"
            + "".join(
                f'<a href="#" data-tab="{k}">{_e(label)}</a>' for k, (label, _) in tabs.items()
            )
            + "</nav></header>"
        ]
        # Kept until the next action: kaiDAW reloads this page when the push it
        # caused lands, and a message cleared on first view would flash and vanish.
        if self.message:
            body.append(f'<p class="msg">{_e(self.message)}</p>')
        for name, (_, content) in tabs.items():
            body.append(
                f'<section class="tab" id="tab-{name}" hidden>' + "\n".join(content) + "</section>"
            )
        return _PAGE.replace("{body}", "\n".join(body))

    @staticmethod
    def _selection(view: ClipView | None, clip_id: str, model: Model, back: str) -> list[str]:
        if view is None:
            return [
                '<p class="dim">Select a clip in kaiDAW, or notes in its piano roll, to see '
                "what produced them.</p>"
                if not clip_id
                else f'<p class="dim">Clip {_e(clip_id)} did not come from this song.</p>'
            ]
        return [
            *_clip_html(view, model, back),
            '<h2>Hand edits in this clip <span class="lvl">daw → higher</span></h2>',
            f'<div data-fragment="/fragment/readings?{urlencode({"clip": view.key, "back": back})}">'
            '<p class="dim">Reading the edits made in kaiDAW…</p></div>',
        ]


def _first_melody(section: dict[str, Any]) -> str | None:
    parts = section["parts"]
    for kind in ("melody", "pattern", "notes"):
        for part in parts:
            if part["plays"] == kind and part["notes"] and part["role"] != "rhythm":
                return part["track"]
    return parts[0]["track"] if parts else None


def _slot_key(slot: Any) -> str:
    from pypulang.compiler.locs import loc_key

    return loc_key(slot.location)


def _e(value: Any) -> str:
    return html.escape(str(value))


def _form(level: str, target: str, field: str, value: Any, back: str, width: int = 10) -> str:
    shown = "" if value is None else value
    if isinstance(shown, bool):
        shown = "on" if shown else "off"
    return (
        f'<form method="post" action="/edit" class="inline">'
        f'<input type="hidden" name="level" value="{_e(level)}">'
        f'<input type="hidden" name="target" value="{_e(target)}">'
        f'<input type="hidden" name="field" value="{_e(field)}">'
        f'<input type="hidden" name="back" value="{_e(back)}">'
        f'<input name="value" value="{_e(shown)}" size="{width}" title="Enter to apply">'
        f"</form>"
    )


def _note_row(chain: NoteChain, key: Key) -> str:
    daw = chain.daw
    daw_text = f"{spell(daw[0], key)} @ {daw[1]} for {daw[2]}, vel {daw[3]}" if daw else "—"
    event_text = (
        f"{spell(chain.event[0], key)} @ beat {chain.event[1]} for {chain.event[2]}, vel {chain.event[3]}"
        if chain.event
        else "—"
    )
    edited = ""
    if chain.override:
        edited = (
            '<span class="tag">deleted in the DAW</span>'
            if chain.override.get("deleted")
            else f'<span class="tag">moved in the DAW to {_e(chain.override["note"])}</span>'
        )
    return (
        f"<tr><td>{_e(chain.where)}</td><td>{_e(daw_text)}</td><td>{_e(event_text)}</td>"
        f"<td>{_e(chain.score or '—')}</td>"
        f"<td>{_e(chain.slot.target if chain.slot else '—')}</td>"
        f"<td>{_e(chain.chord.symbol if chain.chord else '—')}</td><td>{edited}</td></tr>"
    )


def _clip_html(view: ClipView, model: Model, back: str) -> list[str]:
    key = Key(*view.key_name.split(" ")) if view.key_name else Key("C", "major")
    out = [
        f'<p class="where"><b>{_e(view.tag)}</b> · {_e(view.track)} · {_e(view.key_name)} · '
        f"{_e(view.meter)} · {view.bars} bars</p>"
    ]
    if view.notes:
        out.append('<h2>Selected notes <span class="lvl">daw → event → score</span></h2>')
        out.append(
            "<table><tr><th>place</th><th>in kaiDAW (ticks)</th><th>event</th><th>score</th>"
            "<th>slot</th><th>chord</th><th></th></tr>"
        )
        out.extend(_note_row(n, key) for n in view.notes)
        out.append("</table>")

    wanted = {n.slot.target for n in view.notes if n.slot} or {s.target for s in view.slots}
    slots = [s for s in view.slots if s.target in wanted]
    if slots:
        out.append(
            f'<h2>Voicings <span class="lvl">score · {_e(view.tag)} only</span></h2>'
            '<p class="dim">The exact notes of a chord in this part. Every hit of the chord '
            "plays them.</p><table><tr><th>slot</th><th>chord</th><th>pattern</th><th>notes</th></tr>"
        )
        for slot in slots:
            out.append(
                f"<tr><td>{_e(slot.target)}</td><td>{_e(slot.chord)}</td><td>{_e(slot.kind)}</td>"
                f"<td>{_form('score', slot.target, 'pitches', ' '.join(spell(p, key) for p in slot.pitches), back, 24)}</td></tr>"
            )
        out.append("</table>")

    if view.chords:
        out.append(
            f'<h2>Chords <span class="lvl">score · {_e(view.tag)} only</span> and '
            f'<span class="lvl">intent · every {_e(view.section)}</span></h2>'
            "<table><tr><th>at</th><th>this time only</th><th>every time</th></tr>"
        )
        for chord in view.chords:
            out.append(
                f"<tr><td>{_e(chord.position)}</td>"
                f"<td>{_form('score', chord.score_target(view.tag), 'chord', chord.symbol, back)}</td>"
                f"<td>{_form('intent', chord.intent_target(view.section), 'chord', chord.written, back)}</td></tr>"
            )
        out.append("</table>")

    track = view.track_info
    if track is not None:
        out.append(
            f'<h2>The {_e(view.track)} part <span class="lvl">intent · every {_e(view.section)}</span></h2>'
            "<table>"
        )
        for name, value in track.settings.items():
            if name == "pattern":
                text = value["kind"] + (
                    " " + json.dumps(plain(value["params"])) if value["params"] else ""
                )
                hint = "a pattern name, optionally followed by its parameters as JSON"
            elif name == "melody":
                text, hint = (
                    value,
                    "motifs and how each is developed, such as: hook; hook +1; hook end 1",
                )
            else:
                text, hint = (
                    value,
                    {
                        "voicing": "rootless(52,72), drop2, close… or empty for none",
                        "octave": "octaves up or down",
                        "velocity": "1–127",
                        "muted": "on or off",
                    }[name],
                )
            out.append(
                f"<tr><td>{_e(name)}</td><td>{_form('intent', track.target, name, text, back, 28)}</td>"
                f'<td class="dim">{_e(hint)}</td></tr>'
            )
        out.append("</table>")
        if track.motifs:
            out.append(
                '<h2>Its motifs <span class="lvl">intent · everywhere each is used</span></h2>'
                "<table>"
            )
            for motif, notes in track.motifs.items():
                out.append(
                    f"<tr><td>{_e(motif)}</td><td>{_form('intent', f'motif/{motif}', 'notes', notes, back, 28)}</td>"
                    '<td class="dim">scale degrees and note values, such as 5/8 6 1\'/4 7/8</td></tr>'
                )
            out.append("</table>")
    return out


def _lift_html(
    view: ClipView, model: Model, found: list[lift.Suggestion] | None, back: str
) -> list[str]:
    edited = [loc for loc in model.overrides.notes if loc.startswith(view.key + "/")]
    out = [
        f'<p class="dim">{len(edited)} note edit(s) made in kaiDAW are kept here, each read '
        "as the higher edits it might mean; every reading is checked by recompiling.</p>",
    ]
    if found is None:
        return out
    if not found:
        out.append('<p class="dim">No higher reading explains them; they stay note edits.</p>')
        return out
    out.append(
        "<table><tr><th>reading</th><th>edits</th><th>explains</th><th>also changes</th><th></th></tr>"
    )
    for index, suggestion in enumerate(found):
        edits = "<br>".join(_e(f"{e.key} → {e.value}") for e in suggestion.edits)
        out.append(
            f"<tr><td>{_e(suggestion.reason)}</td><td>{edits}</td>"
            f"<td>{len(suggestion.explains)} of {suggestion.in_scope}</td>"
            f"<td>{suggestion.disturbs} untouched note(s)</td>"
            f'<td><form method="post" action="/lift/accept" class="inline">'
            f'<input type="hidden" name="clip" value="{_e(view.key)}">'
            f'<input type="hidden" name="index" value="{index}">'
            f'<input type="hidden" name="back" value="{_e(back)}">'
            f"<button>keep this</button></form></td></tr>"
        )
    out.append("</table>")
    return out


def _variations_html(model: Model, back: str) -> list[str]:
    found = sites(model.overrides)
    if not found:
        return []
    out = [
        "<h2>Variations</h2>",
        '<p class="dim">Alternatives proposed for a place in the song, by you or an agent. '
        "Picking one applies its edits; the source is always an option.</p><table>",
    ]
    for site, alternatives in found.items():
        picked = model.overrides.choices.get(site, SOURCE)
        for name, description in [(SOURCE, "as written")] + [
            (v.name, v.description) for v in alternatives
        ]:
            mark = "●" if name == picked else ""
            button = (
                ""
                if name == picked
                else f'<form method="post" action="/pick" class="inline">'
                f'<input type="hidden" name="site" value="{_e(site)}">'
                f'<input type="hidden" name="name" value="{_e(name)}">'
                f'<input type="hidden" name="back" value="{_e(back)}">'
                f"<button>pick</button></form>"
            )
            out.append(
                f"<tr><td>{_e(site)}</td><td>{mark} {_e(name)}</td>"
                f'<td class="dim">{_e(description)}</td><td>{button}</td></tr>'
            )
    out.append("</table>")
    return out


def _edits_html(model: Model, back: str) -> list[str]:
    edits = model.overrides.edit_list()
    report = model.result.edits
    out = ["<h2>Edits above the notes</h2>"]
    if not edits:
        out.append(
            '<p class="dim">None yet. Edits made here are kept in the song\'s overrides.</p>'
        )
    else:
        out.append("<table>")
        for edit in edits:
            status = "applied"
            if any(s.startswith(edit.key) for s in report.stale):
                status = "stale — the source changed under it"
            if any(s.startswith(edit.key) for s in report.orphaned):
                status = "orphaned — the source no longer has this place"
            out.append(
                f"<tr><td>{_e(edit.key)}</td><td>{_e(edit.base)} → {_e(edit.value)}</td>"
                f'<td class="dim">{_e(status)}</td><td><form method="post" action="/drop" class="inline">'
                f'<input type="hidden" name="key" value="{_e(edit.key)}">'
                f'<input type="hidden" name="back" value="{_e(back)}">'
                f'<button title="Go back to what the source says">drop</button></form></td></tr>'
            )
        out.append("</table>")
    return out


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>puLang source</title>
<style>
:root { color-scheme: dark; --ink:#d8dde6; --dim:#7d8594; --line:#2a2f3a; --panel:#161a21;
        --accent:#5ab0ff; --warm:#f2b25c; --add:#7fd18b; --del:#ef8a8a; }
body { margin:0; padding:0 14px 14px; background:#0f1217; color:var(--ink);
       font:12px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
header { position:sticky; top:0; background:#0f1217; padding:8px 0 6px; z-index:1;
         display:flex; gap:16px; align-items:baseline; border-bottom:1px solid var(--line); }
h1 { font-size:13px; margin:0; color:var(--accent); font-weight:600; }
nav a { color:var(--dim); text-decoration:none; margin-right:12px; }
nav a.on { color:var(--ink); border-bottom:2px solid var(--accent); }
nav a:hover { color:var(--ink); }
h2 { font-size:12px; margin:14px 0 4px; font-weight:600; }
.lvl { font-weight:400; color:#0f1217; background:var(--warm); border-radius:2px; padding:0 4px; }
.dim { color:var(--dim); font-weight:400; }
.where { margin:8px 0 2px; }
.form a { color:var(--accent); text-decoration:none; }
.msg { background:#1d2a1d; border:1px solid #2f4a2f; padding:4px 8px; border-radius:3px; margin:8px 0; }
.tag { color:#0f1217; background:#e7b0ff; border-radius:2px; padding:0 4px; }
.ed { color:#0f1217; background:var(--warm); border-radius:2px; padding:0 4px; margin-left:4px; }
.line { color:var(--dim); font-weight:400; cursor:help; }
.sec { border-top:1px solid var(--line); margin-top:10px; }
table { border-collapse:collapse; }
td, th { border-bottom:1px solid var(--line); padding:2px 8px 2px 0; text-align:left;
         vertical-align:middle; }
th { color:var(--dim); font-weight:400; }
tr.sel td { background:#1b2533; }
form.inline { display:inline; margin:0; }
input, button { background:var(--panel); color:var(--ink); border:1px solid var(--line);
                border-radius:3px; font:inherit; padding:1px 5px; }
input.edited { border-color:var(--warm); }
input:focus { border-color:var(--accent); outline:none; }
button { cursor:pointer; } button:hover { border-color:var(--accent); }
button.small { padding:0 4px; margin-left:2px; }
textarea { width:100%; max-width:760px; box-sizing:border-box; background:var(--panel);
           color:var(--ink); border:1px solid var(--line); border-radius:3px; font:inherit; padding:4px 6px; }
form.ask div { margin:4px 0 8px; } label { margin-right:10px; }
.run { border-top:1px solid var(--line); margin-top:8px; }
.answer { white-space:pre-wrap; max-width:760px; }
details ol { margin:4px 0; padding-left:22px; color:var(--dim); }
pre.diff { background:var(--panel); border:1px solid var(--line); padding:6px 8px; overflow-x:auto; }
pre.diff .add { color:var(--add); } pre.diff .del { color:var(--del); } pre.diff .hunk { color:var(--dim); }
</style></head><body>
{body}
<script>
(() => {
  const get = (k, s = localStorage) => { try { return s.getItem(k) || ""; } catch { return ""; } };
  const set = (k, v, s = localStorage) => { try { s.setItem(k, v); } catch { /* per viewer only */ } };
  const clip = new URLSearchParams(location.search).get("clipId") || "";
  // A new selection in kaiDAW shows what produced it; otherwise stay where you were,
  // since kaiDAW reloads this page after every change.
  const fresh = clip && clip !== get("pulang.clip");
  set("pulang.clip", clip);
  const loaded = new Set();
  function show(name) {
    if (!document.getElementById("tab-" + name)) name = "song";
    for (const s of document.querySelectorAll("section.tab")) s.hidden = s.id !== "tab-" + name;
    for (const a of document.querySelectorAll("nav a")) a.classList.toggle("on", a.dataset.tab === name);
    set("pulang.tab", name);
    for (const el of document.querySelectorAll("#tab-" + name + " [data-fragment]")) {
      if (loaded.has(el)) continue;
      loaded.add(el);
      load(el);
    }
    return name;
  }
  // A fragment with data-poll is fetched again while something in it is running,
  // and the page reloads when it stops, since the song may have changed.
  function load(el, wasRunning) {
    fetch(el.dataset.fragment).then((r) => r.text()).then((h) => {
      el.innerHTML = h;
      const running = Boolean(el.querySelector("[data-running]"));
      if (wasRunning && !running) location.reload();
      else if (running && el.hasAttribute("data-poll")) setTimeout(() => load(el, true), 2000);
    }).catch(() => { el.innerHTML = '<p class="dim">Could not load this part.</p>'; });
  }
  const tab = show(fresh ? "selection" : get("pulang.tab") || "song");
  for (const a of document.querySelectorAll("nav a")) {
    a.onclick = (e) => {
      e.preventDefault();
      show(a.dataset.tab);
      const row = a.dataset.tab === "song" && document.querySelector("tr.sel");
      if (row) row.scrollIntoView({ block: "center" }); else scrollTo(0, 0);
    };
  }
  scrollTo(0, Number(get("pulang.scroll." + tab, sessionStorage)) || 0);
  addEventListener("pagehide", () => set("pulang.scroll." + get("pulang.tab"), String(scrollY), sessionStorage));
})();
</script>
</body></html>
"""


class _Handler(BaseHTTPRequestHandler):
    companion: Companion

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet
        return

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        try:
            self.send_response(status)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page reloaded, as kaiDAW makes it after every change

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/inspect"):
                self._send(200, self.companion.page(query))
            elif url.path == "/fragment/readings":
                self._send(200, self.companion.readings(query["clip"], query.get("back", "/")))
            elif url.path == "/fragment/fold":
                self._send(200, self.companion.fold_preview(query.get("back", "/")))
            elif url.path == "/fragment/agent":
                self._send(200, self.companion.runs(query.get("back", "/")))
            elif url.path == "/compose":
                self._send(200, self.companion.compose_page())
            elif url.path == "/compose/stamp":
                self._send(
                    200, json.dumps({"stamp": self.companion._stamp_now()}), "application/json"
                )
            elif url.path == "/live/stamp":
                self._json({"stamp": self.companion.live.stamp()})
            elif url.path == "/live/part":
                self._json(self.companion.live.part(query.get("name", "")))
            elif url.path == "/live/song":
                since = query.get("since")
                self._json(self.companion.live.current(int(since) if since else None))
            elif url.path == "/live/watch":
                live = self.companion.live
                rev = int(query.get("rev", "-1"))
                timeout = min(60.0, float(query.get("timeout", "20")))
                self._json(live.wait(rev, timeout, query.get("id", "")))
            elif url.path == "/live/session":
                self._json(self.companion.live.session.get())
            elif url.path == "/live/sketch":
                self._json(
                    {"parts": self.companion.live.session.sketch(), "sounds": list(SKETCH_SOUNDS)}
                )
            elif url.path == "/live/resolve":
                self._json(self._resolve(query.get("spec", "")))
            elif url.path.startswith("/web/"):
                self._static(url.path[len("/web/") :])
            elif url.path == "/health":
                self._send(
                    200,
                    json.dumps(
                        {
                            "ok": True,
                            "song": str(self.companion.path),
                            "file": str(self.companion.path.resolve()),
                            "listeners": self.companion.live.listeners(),
                        }
                    ),
                    "application/json",
                )
            else:
                self._send(404, "not found", "text/plain")
        except Exception:  # noqa: BLE001 — a page that says what broke beats a dead socket
            self._send(500, f"<pre>{_e(traceback.format_exc())}</pre>")

    def _json(self, data: Any, status: int = 200) -> None:
        self._send(status, json.dumps(data, default=str), "application/json")

    def _static(self, name: str) -> None:
        """A script or style the pages load, from pypulang/web and nowhere else."""
        kinds = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
        web = Path(__file__).parent / "web"
        file = (web / name).resolve()
        if file.parent != web.resolve() or file.suffix not in kinds or not file.is_file():
            self._send(404, "not found", "text/plain")
            return
        self._send(200, file.read_text(), kinds[file.suffix])

    def _resolve(self, spec: str) -> dict[str, Any]:
        """A stretch of the song by name ("drop:hook", "5-8"), as ticks and bars."""
        song = self.companion.live.current()["song"]
        if song is None:
            return {"error": "The song has not compiled yet"}
        try:
            start, end = resolve(spec, song)
        except ValueError as problem:
            return {"error": str(problem)}
        return {"from": start, "to": end, "bars": describe(song, start, end)}

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", 0))
        raw = self.rfile.read(length).decode()
        if self.path == "/live/pull":
            try:
                self._json(self.companion.live.pull(json.loads(raw or "{}")))
            except Exception:  # noqa: BLE001 — the plugin shows what broke
                self._json({"ok": False, "error": traceback.format_exc(limit=4)}, 500)
            return
        if self.path in ("/live/session", "/live/sketch"):
            try:
                body = json.loads(raw or "{}")
                live = self.companion.live
                if self.path == "/live/session":
                    by = str(body.pop("by", ""))
                    self._json(live.set_session(body, by))
                else:
                    self._json({"parts": live.set_sketch(str(body["part"]), body.get("sound"))})
            except (ValueError, KeyError, TypeError) as problem:
                self._json({"error": str(problem)}, 400)
            return
        if self.path.startswith("/compose/"):
            try:
                body = json.loads(raw or "{}")
                companion = self.companion
                if self.path == "/compose/view":
                    self._json(companion.compose_view(body))
                elif self.path == "/compose/apply":
                    self._json(companion.compose_apply(body.get("pending") or []))
                elif self.path == "/compose/ab":
                    self._json(companion.compose_ab(body.get("side", "")))
                else:
                    self._json({"error": "not found"}, 404)
            except Exception:  # noqa: BLE001 — the page shows what broke
                self._json({"error": traceback.format_exc()}, 500)
            return
        form = {k: v[0] for k, v in parse_qs(raw).items()}
        back = form.get("back", "/inspect")
        companion = self.companion
        try:
            if self.path == "/edit":
                companion.message = companion.edit(
                    form["level"], form["target"], form["field"], form.get("value", "")
                )
            elif self.path == "/drop":
                companion.message = companion.drop(form["key"])
            elif self.path == "/pick":
                companion.message = companion.pick(form["site"], form["name"])
            elif self.path == "/fold":
                companion.message = companion.fold()
            elif self.path == "/agent":
                companion.message = companion.ask(
                    form.get("prompt", ""), form.get("mode", "propose")
                )
            elif self.path == "/agent/stop":
                companion.agent.stop()
                companion.message = "Stopped the agent"
            elif self.path == "/lift/accept":
                companion.message = companion.accept(form["clip"], int(form["index"]))
            else:
                self._send(404, "not found", "text/plain")
                return
        except (ValueError, KeyError, IndexError) as error:
            companion.message = f"Not applied: {error}"
        self.send_response(303)
        self.send_header("location", back)
        self.end_headers()


def serve(song: str | Path, client: KaidawClient | None, listen: int = DEFAULT_LISTEN) -> None:
    """Serve the page until interrupted."""
    server = make_server(song, client, listen)
    print(f"puLang source panel on http://127.0.0.1:{listen} — set it in kaiDAW's source tab")
    print(f"Compose and listen in a browser: http://127.0.0.1:{listen}/compose")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def make_server(
    song: str | Path, client: KaidawClient | None, listen: int = DEFAULT_LISTEN
) -> ThreadingHTTPServer:
    """The server, bound and watching the song, but not yet serving."""
    companion = Companion(song, client)
    handler = type("Handler", (_Handler,), {"companion": companion})
    server = ThreadingHTTPServer(("127.0.0.1", listen), handler)
    server.companion = companion  # type: ignore[attr-defined]
    companion.live.watch()
    return server
