# Projections: hearing a song while you write it

puLang is the composition layer and nothing else. Everything that plays or shows a song
(a browser viewer, a sketch player, Logic through puLang Live, kaiDAW, an offline renderer)
is a projection: it reads the compiled song and never holds its own copy of the music.
A projection that wants to change the song does it through puLang's edit model.

The point is a fast edit-and-hear loop. Edit `song.py` in a code editor, save, and within
seconds hear the change looping over the stretch you chose, without stopping. That works
with only a browser open, and the song file says nothing about sound or transport.

```sh
pulang play song.py --loop drop:hook    # loop a rehearsal mark
pulang play song.py --bars 1-5 --loop   # loop bars 1 to 5
pulang play song.py --from 25           # play once from bar 25
```

`pulang play` starts `pulang serve` if it is not running, opens the compose page in a
browser, and tells it what to play. In the page, Space plays and stops, dragging along the
bar ruler under the form loops those bars, and clicking it plays from a bar. Save the song
and the player swaps in what changed at the next bar.

## How it fits together

```
┌──────────────────────────── puLang ─────────────────────────────┐
│                                                                  │
│  song.py ──compile──►  HUB (pulang serve)                        │
│                        · the compiled song, and what changed     │
│                        · the SESSION: loop, play from, solo, mute│
│                          ▲                       │               │
│              sets session│                       │ plays it      │
│                          │                       ▼               │
│                   VIEWER (browser)  ◄──►  SKETCH PLAYER (browser) │
│                   form, staff, roll,      sounds by role          │
│                   playhead                                        │
└──────────────────────────────┬───────────────────────────────────┘
                               │ the contract: parts in ticks, tempo, form,
                               │ marks, phrases, changes, session
            ┌──────────────────┼──────────────────┐
            ▼                  ▼                  ▼
      Logic (puLang Live)   kaiDAW         offline renderers
```

| Layer | Holds | Lives in |
|---|---|---|
| Composition | Notes, harmony, form, and the song's places: sections, rehearsal marks, phrase lengths | `song.py` |
| Hub | Compiling on save, the edits, the contract, what each save changed, the session | `pulang serve` (`pypulang/live.py`) |
| Session | Loop, where play starts, solo, mute, where an edit lands, whether to follow | `song.pulang/session.json`, never the song |
| Viewer | Form map, bar ruler, staff, piano roll, playhead; edits written back through the hub | `/compose` (`pypulang/web/compose.html`) |
| Sketch player | Browser audio, a sound per part chosen by role | `pypulang/web/sketch.js`; choices in `song.pulang/sketch.json` |
| Players outside puLang | Logic through puLang Live, kaiDAW, offline renderers | Integrations (see `plugin/README.md`) |

## Decisions

**The song's places are music; listening is not.** A score has rehearsal letters and
phrase lengths, and those belong in the song. "I'm looping bars 1 to 5", solo and mute do
not. Players refer to the song's names instead: `--loop drop:hook`, or a mark on the ruler.

```python
drop = song.section("drop", bars=16)
drop.mark("hook", bars=(9, 16))   # bars 9 to 16 of the drop
drop.phrases(4)                   # four-bar phrases (the default); phrases(4, 4, 8) also works
```

A mark names a stretch of bars inside a section; a section made with `transform` keeps its
marks and phrases. Phrase lengths say where a live player may land an edit without cutting
a phrase in half. A section that names none is heard in fours.

**One clock per session.** Whoever is making sound keeps time and everyone else follows. With
only a browser, the sketch player is the clock and the hub holds the session, so a terminal
(`pulang play`) or a second window can move it. Inside kaiDAW, kaiDAW's transport is the
clock, as before.

**Edits go through the hub.** Players and viewers only read. An edit made in the compose page
is kept in the song's overrides and compiled like any other; a saved song file is compiled the
moment it is saved. Either way the hub tells every player what changed.

**Sound lives with each player.** The song names parts and roles. The sketch player plays a
bass part with a bass and a rhythm part on the General MIDI drum map, unless the listener
picks another sound in the page's mix; that choice goes in `sketch.json` beside the song, not
in it. Logic chooses its own sounds on its tracks. Songs that still declare `rack()` keep
working for kaiDAW; moving those into per-player bindings is not done yet (see below).

## The contract

Every player reads the same thing from the hub:

| Route | What it is |
|---|---|
| `GET /live/song?since=N` | The song: each part's notes `[start, duration, pitch, velocity]` and controller lanes in ticks; `tempo` as `[[tick, bpm]]`; `meters`; `form` (each section as played, with its bars, marks and phrases in ticks); `bars` and `phrases` (every bar's and phrase's first tick); `end`. With `since`, also `changes` and a one-line `summary`. |
| `GET /live/watch?rev=R` | Waits until the song is recompiled (or fails to compile) or the session changes, then answers with the new `rev`, `version`, `error` and `session`. A page holds one of these open at a time. |
| `GET`, `POST /live/session` | The session. A POST changes the fields it names; `cue: true` asks the clock to start again at `at`, and `until` stops it there. |
| `GET`, `POST /live/sketch` | The sketch player's sound for each part where one was chosen. |
| `GET /live/resolve?spec=drop:hook` | A stretch named the way `pulang play` names one, as ticks and bars. |
| `GET /live/part?name=bass`, `/live/stamp`, `POST /live/pull` | What puLang Live uses (see `plugin/README.md`). |

`changes` lists each part that sounds different and the bars it differs in, counted from 1:
`[{"part": "lead", "bars": [[33, 40]], "from": tick, "to": tick}]`. The hub keeps the
changes of the last 32 compiles, so a player a few versions behind is told everything it
missed; one further behind gets `null` and takes the whole song.

## How the loop feels

1. Save `song.py`. The hub notices within a tenth of a second and compiles. A compile takes
   0.1 to 3 s depending on the song (Neon Noir 0.2 s, Glass Alley about 2 s).
2. The page hears of it at once, fetches the song, and shows what changed: a toast such as
   "lead bar 3 changed · plays from bar 4", and the changed bars lit on the ruler.
3. The sketch player swaps the new version in at the next bar line (or the next phrase, the
   next pass of the loop, or at once: the page's "edits land" menu, or `--swap`). Notes
   already sounding ring on, so a held chord is not struck again; bars already played this
   pass change on the next one.
4. The roll and the staff light the notes as they sound, and the view follows the section
   that is playing (F turns that off; choosing a section by hand turns it off too).
5. A song that stops compiling keeps the last version playing, with the error in the header.

Keys in the page, outside kaiDAW: Space plays or stops (stopping goes back to where play
began), L loops the section on screen, Shift+L stops looping, F follows. Double-clicking the
ruler stops looping too.

The sketch player schedules notes a little ahead of the audio clock from a worker, so it
keeps time with the window behind an editor; while the page is hidden it looks a second
ahead, so an edit then lands a bar or so later. Browsers start audio only after a click or
a key press, so a page opened by `pulang play` asks for one.

## What is built, and what is not

| Phase | State |
|---|---|
| 1. This write-up | Done |
| 2. Viewer and sketch player in a plain browser | Done: own transport, bar ruler, loop by dragging, play from a bar, sounds by role, mix with solo and mute, compile on save |
| 3. Change stream and hot swap | Done: parts and bars per compile, swaps at the next bar, phrase or pass |
| 4. The song's places in the language | Marks and phrase lengths done. Open repeats (`vamp(until=...)`) and named gestures in place of raw `midi.ccNN` lanes are not built |
| 5. Bindings | The sketch player's are (`sketch.json`). `rack()` and `instrument=` still live in songs, and offline renderers keep their own tables |
| 6. Logic link | Not built: puLang Live does not yet report Logic's playhead and cycle to the hub |
| 7. Partial recompile | Not built: every save compiles the whole song, so a long song's edit-to-hear time is its compile time plus up to a bar |

Smaller gaps: the sketch player plays notes, pitch bend and CC 7/11 as level; other
controller lanes are ignored. It plays the song as kept, not a preview that is pending in the
compose page. Its sounds are sketches: a few oscillators per note, and synthesized drums.
