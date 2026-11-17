"""
The `pulang` command.

    pulang ir song.py --stage score       Print the IR at a stage
    pulang check song.py                  Read through the music for likely mistakes
    pulang trace song.py -o build/        Write the IR after every pass
    pulang midi song.py -o song.mid       Write a MIDI file
    pulang push song.py                   Make kaiDAW hold the song
    pulang status song.py                 Say what a push would do
    pulang pull song.py                   Keep edits made in the DAW
    pulang save song.py <path>            Save the project the server has open
    pulang edits song.py                  List those edits
    pulang drop song.py <location>        Forget one of them
    pulang fold song.py                   Write the edits into the song's source
    pulang render song.py -o song.wav     Bounce it
    pulang stems song.py -o stems/        Bounce each track alone, and measure them
    pulang watch song.py                  Push every time the file is saved
    pulang serve song.py                  Show the IR beside kaiDAW, and edit it there
    pulang play song.py --loop drop:hook  Hear it in a browser, and loop a stretch as you edit
    pulang variations song.py             List each site's alternatives and which is picked
    pulang propose song.py SITE NAME EDIT Keep an alternative, such as motif/hook:notes="..."
    pulang pick song.py SITE NAME         Choose one, or "source"
    pulang audition song.py SITE -o dir/  Render every alternative at a site
    pulang agent TOOL '{"song": ...}'     Run one agent tool: JSON in, JSON out
    pulang mcp                            Serve the agent tools over MCP on stdio
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from fractions import Fraction
from pathlib import Path

from pypulang import analysis
from pypulang.backends.kaidaw import KaidawClient, KaidawError, SongState, pull, push, status
from pypulang.backends.kaidaw.client import DEFAULT_PORT, WslTransport
from pypulang.backends.kaidaw.sync import MASTER
from pypulang.backends.midi import event_to_midi
from pypulang.compiler import print_ir
from pypulang.compiler.check import review
from pypulang.compiler.dialects import event as event_dialect
from pypulang.compiler.pipeline import STAGES
from pypulang.songfile import Song, load_song


def _client(args: argparse.Namespace) -> KaidawClient:
    return KaidawClient(port=args.port)


def _state(args: argparse.Namespace) -> SongState:
    return SongState.beside(args.song)


def _report(song: Song, result_warnings: list[str]) -> None:
    for warning in result_warnings:
        print(f"warning: {warning}", file=sys.stderr)


def cmd_ir(args: argparse.Namespace) -> int:
    result = load_song(args.song).compile(until=args.stage)
    print(print_ir(result.stages[args.stage], locations=args.locations), end="")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    result = load_song(args.song).compile(until="score")
    print(review(result.stages["score"], result.stages["intent"]).summary())
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    result = load_song(args.song).compile(keep_trace=True)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    for index, (name, module) in enumerate(result.trace):
        (out / f"{index:02d}-{name}.mlir").write_text(print_ir(module, locations=True))
    for stage, module in result.stages.items():
        (out / f"{stage}.mlir").write_text(print_ir(module, locations=True))
    print(f"Wrote {len(result.trace) + len(result.stages)} files to {out}")
    return 0


def cmd_midi(args: argparse.Namespace) -> int:
    result = load_song(args.song).compile(until="event")
    event_to_midi(result.stages["event"]).save(args.output)
    print(f"Wrote {args.output}")
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    song = load_song(args.song)
    result = song.compile()
    report = push(result.daw, _client(args), _state(args), fresh=args.fresh)
    _report(song, result.warnings)
    print(report.summary())
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    song = load_song(args.song)
    result = song.compile()
    report = status(result.daw, _client(args), _state(args))
    _report(song, result.warnings)
    print(report.summary())
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    report = pull(_client(args), _state(args))
    print(f"Captured {report.captured} edit(s)")
    return 0


def cmd_save(args: argparse.Namespace) -> int:
    """Save the open project, so it can be reopened in kaiDAW and pushed to again."""
    client = _client(args)
    transport = client.transport
    if isinstance(transport, WslTransport) and args.path[1:3] == ":\\":
        # The server creates the project's files but not its directory.
        drive = args.path[0].lower()
        Path(f"/mnt/{drive}/{args.path[3:].replace(chr(92), '/')}").mkdir(
            parents=True, exist_ok=True
        )
    client.save(args.path)
    print(f"Saved {args.path}")
    return 0


def cmd_edits(args: argparse.Namespace) -> int:
    overrides = _state(args).load_overrides()
    for location, entry in sorted(overrides.notes.items()):
        if entry.get("deleted"):
            print(f"deleted  {location}")
        else:
            print(f"edited   {location}: {entry['base']} -> {entry['note']}")
    for clip, notes in sorted(overrides.added.items()):
        for item in notes:
            print(f"drawn    {clip}: {item['note']}")
    for clip, directive in sorted(overrides.clips.items()):
        print(f"clip     {clip}: {directive}")
    for edit in overrides.edit_list():
        print(f"{edit.level:8s} {edit.key}: {edit.base!r} -> {edit.value!r}")
    if not overrides.count:
        print("No edits.")
    return 0


def cmd_drop(args: argparse.Namespace) -> int:
    state = _state(args)
    overrides = state.load_overrides()
    # An edit above the notes is named "level:target:field", as `pulang edits` lists it.
    if not overrides.drop_edit(args.location) and overrides.notes.pop(args.location, None) is None:
        print(f"No edit at {args.location}", file=sys.stderr)
        return 1
    state.save_overrides(overrides)
    print(f"Dropped {args.location}. The next push restores what the source makes there.")
    return 0


def cmd_fold(args: argparse.Namespace) -> int:
    from pypulang.fold import fold

    result = fold(args.song, write=not args.dry_run)
    if result.diff:
        print(result.diff, end="")
    for line in result.lines():
        print(line)
    if not result.folded and not result.kept:
        print("No edits to fold.")
    elif args.dry_run and result.folded:
        print("Dry run: nothing written.")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from pypulang.serve import serve

    client = None if args.offline else _client(args)
    serve(args.song, client, args.listen)
    return 0


def _http(url: str, body: dict | None = None, timeout: float = 30.0) -> dict | None:
    """GET (or POST `body` as JSON) and read the JSON answer; None when nothing answers."""
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"content-type": "application/json"} if data else {}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return json.loads(answer.read())
    except urllib.error.HTTPError as error:
        try:
            return json.loads(error.read() or b"{}")
        except ValueError:  # a server from before these routes answers 404 in plain text
            return {"error": f"{url} answered {error.code} {error.reason}: is it an older pulang?"}
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _play_request(args: argparse.Namespace, song: dict) -> tuple[dict, str]:
    """What `pulang play` asks of the session, and how to say it."""
    from pypulang.session import describe, resolve

    if args.stop:
        return {"playing": False}, "Stopped"
    changes: dict = {"playing": True, "cue": True}
    said = "Playing"
    loop = args.loop
    if args.bars:
        start, end = resolve(args.bars, song)
        if isinstance(loop, str):
            raise ValueError("--bars names the loop already: use --bars A-B --loop")
        if loop:
            changes.update(loop=[start, end], at=start)
            said = f"Looping {describe(song, start, end)}"
        else:
            changes.update(loop=None, at=start, until=end)
            said = f"Playing {describe(song, start, end)} once"
    elif isinstance(loop, str):
        start, end = resolve(loop, song)
        changes.update(loop=[start, end], at=start)
        said = f"Looping {loop} ({describe(song, start, end)})"
    elif loop:
        changes.update(loop=[0, song["end"]], at=0)
        said = "Looping the whole song"
    if args.from_:
        start, _ = resolve(args.from_, song)
        changes["at"] = start
        if not loop and not args.bars:
            changes["loop"] = None
            said = f"Playing from {args.from_} ({describe(song, start, start + 1)})"
        else:
            said += f", from {args.from_}"
    if args.swap:
        changes["swap"] = args.swap
    for field in ("solo", "mute"):
        names = getattr(args, field)
        if names is not None:
            parts = [n for n in names.split(",") if n]
            unknown = [n for n in parts if n not in song["parts"]]
            if unknown:
                raise ValueError(
                    f"no part {', '.join(unknown)}: the song has {', '.join(sorted(song['parts']))}"
                )
            changes[field] = parts
            said += f"; {field} {', '.join(parts) or 'none'}"
    return changes, said


def cmd_play(args: argparse.Namespace) -> int:
    """
    Hear the song in a browser while editing it: the compose page and its sketch player,
    served by `pulang serve` (started here if it is not running), told what to play.
    """
    import threading
    import webbrowser

    base = f"http://127.0.0.1:{args.listen}"
    health = _http(base + "/health", timeout=2)
    server = None
    if health is not None:
        if (
            Path(health.get("file") or health.get("song", "")).resolve()
            != Path(args.song).resolve()
        ):
            print(
                f"error: port {args.listen} is serving {health.get('song')}; "
                "stop it or pass --listen with another port",
                file=sys.stderr,
            )
            return 1
    else:
        from pypulang.serve import make_server

        server = make_server(args.song, None, args.listen)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    live = _http(base + "/live/song", timeout=120) or {}
    if not live.get("song"):
        print(f"error: the song does not compile:\n{live.get('error', '')}", file=sys.stderr)
        if server is None:
            return 1
    elif "bars" not in live["song"]:
        print(
            f"error: the pulang serve on port {args.listen} is older than pulang play: restart it",
            file=sys.stderr,
        )
        return 1
    else:
        try:
            changes, said = _play_request(args, live["song"])
        except ValueError as problem:
            print(f"error: {problem}", file=sys.stderr)
            return 1
        answer = _http(base + "/live/session", {"by": "cli", **changes}) or {}
        if answer.get("error"):
            print(f"error: {answer['error']}", file=sys.stderr)
            return 1
        print(said)
    page = base + "/compose"
    listening = (health or {}).get("listeners", 0)
    if server is None:
        if listening:
            return 0
        print(f"No page is open: {page}")
    if not args.no_open:
        webbrowser.open(page)
    if server is None:
        return 0
    print(f"Serving {args.song} at {page}. Edit the song and save; Ctrl-C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()
    return 0


def _seconds(song: Song) -> float:
    """How long a piece runs, from its section markers and its tempo map."""
    from pypulang.compiler.tempo import seconds_at, stream_points

    module = song.compile(until="event").stages["event"]
    stream = next(o for o in module.body.block.ops if isinstance(o, event_dialect.StreamOp))
    end = max((s.at.data + s.length.data for s in stream.sections()), default=Fraction(0))
    return seconds_at(end, stream_points(module))


def cmd_render(args: argparse.Namespace) -> int:
    song = load_song(args.song)
    client = _client(args)
    result = song.compile()
    report = push(result.daw, client, _state(args), fresh=args.fresh)
    print(report.summary())

    seconds = _seconds(song) + args.tail
    transport = client.transport
    if isinstance(transport, WslTransport):
        name = f"pulang-{Path(args.output).stem}.wav"
        rendered = client.render(f"{transport.share_win}\\{name}", 0.0, seconds)
        shutil.move(str(transport.share_wsl / name), args.output)
    else:
        rendered = client.render(str(Path(args.output).resolve()), 0.0, seconds)
    print(f"Rendered {rendered['audioSeconds']:.1f}s to {args.output}, peak {rendered['peak']:.3f}")
    return 0


def _render_to(client: KaidawClient, output: Path, start: float, seconds: float) -> dict:
    transport = client.transport
    if isinstance(transport, WslTransport):
        name = f"pulang-{output.stem}.wav"
        rendered = client.render(f"{transport.share_win}\\{name}", start, seconds)
        shutil.move(str(transport.share_wsl / name), output)
        return rendered
    return client.render(str(output.resolve()), start, seconds)


def cmd_stems(args: argparse.Namespace) -> int:
    """
    Bounce each track alone, by soloing it. kaiDAW can only bounce the master.

    Solo is a mix setting and the DAW owns the mix, so each track is put back as
    it was. A soloed track's sends are silenced with everything else, so stems are dry.
    The song is pushed first, as `render` pushes it, so the stems are of the song
    as it now stands.
    """
    song = load_song(args.song)
    client = _client(args)
    state = _state(args)
    report = push(song.compile().daw, client, state)
    if report.operations:
        print(report.summary().splitlines()[0])
    lock = state.load_lock()
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    seconds = args.seconds or _seconds(song) + 2.0
    rows = []
    for name, info in lock.tracks.items():
        if name == MASTER:
            continue
        client.apply(
            [{"type": "SetTrackState", "trackId": info["id"], "soloed": True}],
            client.revision(),
            "pulang stems: solo",
        )
        try:
            path = out / f"{name}.wav"
            _render_to(client, path, args.start, seconds)
        finally:
            client.apply(
                [{"type": "SetTrackState", "trackId": info["id"], "soloed": False}],
                client.revision(),
                "pulang stems: unsolo",
            )
        samples, rate = analysis.load(str(path))
        rows.append(analysis.measure(samples, rate, name))
    print(analysis.report(rows))
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    path = Path(args.song)
    client = _client(args)
    last = 0.0
    print(f"Watching {path}. Ctrl-C stops.")
    while True:
        modified = path.stat().st_mtime
        if modified != last:
            last = modified
            try:
                result = load_song(path).compile()
                print(push(result.daw, client, _state(args)).summary())
            except (KaidawError, ValueError, KeyError, SyntaxError) as error:
                # A song mid-edit is often broken. Say so and keep watching.
                print(f"error: {error}", file=sys.stderr)
        time.sleep(args.interval)


def _edit_spec(text: str) -> dict:
    """ "[level:]target:field=value", the value read as JSON when it is JSON."""
    place, sep, value = text.partition("=")
    if not sep:
        raise SystemExit(f"error: an edit is target:field=value, not {text!r}")
    parts = place.split(":")
    if len(parts) == 2:
        parts.insert(0, "intent")
    if len(parts) != 3:
        raise SystemExit(f"error: an edit is [level:]target:field=value, not {text!r}")
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    return {"level": parts[0], "target": parts[1], "field": parts[2], "value": parsed}


def _agent_call(function, **arguments) -> int:
    from pypulang.agent import ToolError, plain

    try:
        result = function(**arguments)
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(result if isinstance(result, str) else json.dumps(plain(result), indent=1))
    return 0


def cmd_variations(args: argparse.Namespace) -> int:
    from pypulang.agent import variations

    found = variations(str(args.song))
    if not found:
        print("No variations.")
    for site, info in found.items():
        print(f"{site}:")
        names = ["source", *(a["name"] for a in info["alternatives"])]
        notes = {a["name"]: a["description"] for a in info["alternatives"]}
        for name in names:
            mark = "*" if info["picked"] == name else " "
            print(f"  {mark} {name}" + (f"  {notes[name]}" if notes.get(name) else ""))
    return 0


def cmd_propose(args: argparse.Namespace) -> int:
    from pypulang.agent import propose

    return _agent_call(
        propose,
        song=str(args.song),
        site=args.site,
        name=args.name,
        edits=[_edit_spec(e) for e in args.edits],
        description=args.description,
        author=args.author,
    )


def cmd_pick(args: argparse.Namespace) -> int:
    from pypulang.agent import pick

    return _agent_call(pick, song=str(args.song), site=args.site, name=args.name)


def cmd_audition(args: argparse.Namespace) -> int:
    from pypulang.agent import audition

    return _agent_call(
        audition,
        song=str(args.song),
        site=args.site,
        out_dir=args.output,
        section=args.section,
        port=args.port,
    )


def cmd_agent(args: argparse.Namespace) -> int:
    from pypulang.agent import TOOLS
    from pypulang.mcp import _bad_arguments, usage

    if args.tool in (None, "help"):
        # Every tool and its arguments: the same schemas `pulang mcp` serves.
        print("\n\n".join(usage(name) for name in TOOLS))
        return 0
    if args.tool not in TOOLS:
        print(f"error: no tool {args.tool!r}; tools are {', '.join(TOOLS)}", file=sys.stderr)
        return 1
    try:
        arguments = json.loads(args.arguments) if args.arguments else {}
    except json.JSONDecodeError as error:
        print(f"error: the arguments are not JSON: {error}\n{usage(args.tool)}", file=sys.stderr)
        return 1
    if (bad := _bad_arguments(args.tool, arguments)) is not None:
        print(f"error: {bad}", file=sys.stderr)
        return 1
    return _agent_call(TOOLS[args.tool], **arguments)


def cmd_mcp(args: argparse.Namespace) -> int:
    from pypulang.mcp import serve

    serve()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pulang", description="Compile music.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("song", help="A .py song, or a text file of intent IR")
        sub.set_defaults(handler=handler)
        return sub

    def with_port(sub: argparse.ArgumentParser) -> argparse.ArgumentParser:
        sub.add_argument("--port", type=int, default=DEFAULT_PORT, help="kaiDAW's port")
        return sub

    ir = command("ir", cmd_ir, "Print the IR at a stage")
    ir.add_argument("--stage", choices=STAGES, default="intent")
    ir.add_argument("--locations", action="store_true", help="Include source locations")

    command("check", cmd_check, "Read through the music for likely mistakes")

    trace = command("trace", cmd_trace, "Write the IR after every pass")
    trace.add_argument("-o", "--output", default="build")

    midi = command("midi", cmd_midi, "Write a MIDI file")
    midi.add_argument("-o", "--output", required=True)

    push_cmd = with_port(command("push", cmd_push, "Make kaiDAW hold the song"))
    push_cmd.add_argument("--fresh", action="store_true", help="Build it from nothing here")

    with_port(command("status", cmd_status, "Say what a push would do"))
    with_port(command("pull", cmd_pull, "Keep edits made in the DAW"))
    save = with_port(command("save", cmd_save, "Save the open project"))
    save.add_argument("path", help="A project directory the server can write")
    command("edits", cmd_edits, "List edits made in the DAW")
    serve_cmd = with_port(
        command("serve", cmd_serve, "Show the IR beside kaiDAW, and edit it there")
    )
    serve_cmd.add_argument("--listen", type=int, default=8950, help="This page's port")
    serve_cmd.add_argument(
        "--offline", action="store_true", help="Edit the song without pushing to kaiDAW"
    )
    play_cmd = command("play", cmd_play, "Hear the song in a browser while editing it")
    play_cmd.add_argument(
        "--loop",
        nargs="?",
        const=True,
        default=None,
        help="Loop a stretch: drop, drop#2, drop:hook, 5-8; alone, the whole song",
    )
    play_cmd.add_argument(
        "--from", dest="from_", metavar="WHERE", help="Play from here: a bar (25) or a place"
    )
    play_cmd.add_argument("--bars", help="Bars A-B: played once, or looped with --loop")
    play_cmd.add_argument(
        "--swap", choices=("bar", "phrase", "loop", "now"), help="Where a saved edit lands"
    )
    play_cmd.add_argument("--solo", help="Parts to hear alone, by name: lead,bass ('' for none)")
    play_cmd.add_argument("--mute", help="Parts to silence, by name ('' for none)")
    play_cmd.add_argument("--stop", action="store_true", help="Stop playing")
    play_cmd.add_argument("--listen", type=int, default=8950, help="pulang serve's port")
    play_cmd.add_argument("--no-open", action="store_true", help="Don't open a browser")
    drop = command("drop", cmd_drop, "Forget one edit")
    drop.add_argument("location")
    fold_cmd = command("fold", cmd_fold, "Write the edits into the song's source")
    fold_cmd.add_argument("--dry-run", action="store_true", help="Show the change only")

    render = with_port(command("render", cmd_render, "Push, then bounce to a WAV"))
    render.add_argument("-o", "--output", required=True)
    render.add_argument("--tail", type=float, default=2.0, help="Seconds of release to keep")
    render.add_argument("--fresh", action="store_true", help="Build it from nothing here")

    stems = with_port(command("stems", cmd_stems, "Bounce each track alone"))
    stems.add_argument("-o", "--output", required=True)
    stems.add_argument("--start", type=float, default=0.0, help="Seconds to start from")
    stems.add_argument("--seconds", type=float, default=0.0, help="Length (default: all of it)")

    watch = with_port(command("watch", cmd_watch, "Push every time the file is saved"))
    watch.add_argument("--interval", type=float, default=0.5)

    command("variations", cmd_variations, "List each site's alternatives and which is picked")
    propose_cmd = command("propose", cmd_propose, "Keep an alternative at a site, unpicked")
    propose_cmd.add_argument("site", help='Such as "chorus hook"')
    propose_cmd.add_argument("name", help="The alternative's name")
    propose_cmd.add_argument("edits", nargs="+", help="[level:]target:field=value, one or more")
    propose_cmd.add_argument("--description", default="")
    propose_cmd.add_argument("--author", default="")
    pick_cmd = command("pick", cmd_pick, "Choose an alternative at a site")
    pick_cmd.add_argument("site")
    pick_cmd.add_argument("name", help='An alternative, or "source"')
    audition_cmd = with_port(
        command("audition", cmd_audition, "Render every alternative at a site, for comparing")
    )
    audition_cmd.add_argument("site")
    audition_cmd.add_argument("-o", "--output", required=True, help="A folder for the WAVs")
    audition_cmd.add_argument("--section", help='An occurrence to hear it in, such as "chorus#1"')

    agent_cmd = commands.add_parser("agent", help="Run one agent tool: JSON in, JSON out")
    agent_cmd.add_argument(
        "tool", nargs="?", help="A tool; leave it out to list every tool and its arguments"
    )
    agent_cmd.add_argument("arguments", nargs="?", help='Its arguments as JSON, {"song": ...}')
    agent_cmd.set_defaults(handler=cmd_agent)
    mcp_cmd = commands.add_parser("mcp", help="Serve the agent tools over MCP on stdio")
    mcp_cmd.set_defaults(handler=cmd_mcp)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except KaidawError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        # `pulang ir song.py | head` closes the pipe early, which is not an error.
        sys.stderr.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
