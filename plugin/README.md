# puLang Live

A MIDI effect that plays one part of a puLang song from the DAW's playhead. Put it in the
MIDI FX slot of a software instrument track in Logic, and that track plays its part of the
song through Logic's instrument. The song stays in `pulang serve`; nothing is imported
into the DAW. Save the song file and the track plays the new version on its next pass.

```
song.py ──► pulang serve ──/live/part──► puLang Live (MIDI FX) ──► Logic instrument ──► mixer
              compiles,                    plays the part from
              keeps edits                  Logic's playhead
```

This is a test plugin: the smallest thing that answers whether puLang can play live in a
DAW. It has no compose view of its own (it opens the compose page in a browser).

## What it does

- **Follows the track's name.** A track named `bass` plays the song's `bass` part (any
  case). Or pick a part from the plugin's window.
- **Follows the host.** Logic's play, stop, locate, cycle and tempo drive it. It plays in
  beats, so the notes line up whatever tempo Logic is set to.
- **Picks up changes on its own.** It polls `/live/stamp` four times a second and fetches
  its part again when the song file, its `overrides.json` or the chosen part changes.
  A song that stops compiling keeps the last version playing, with the error shown.
- **Remembers the last part it played** in the DAW project, so a project opened without
  `pulang serve` running still plays.
- **Lets MIDI through.** A region on the track or a keyboard still plays alongside the part.

Notes, velocities, pitch bend, channel pressure and CC lanes are played on channel 1. On a
start, a locate or a cycle jump, notes already under the playhead start at once and each
controller is set to the value it holds there.

## Printing a part to a region

To edit a part's notes in the DAW, print it: drag **Drag to a track to print** from the
plugin's window onto the track, at bar 1. The drag carries the part as a MIDI file (notes,
velocities and controller lanes, exactly as the plugin plays them), so the DAW makes the
region itself. Logic asks whether to import tempo information: answer **No**, since the file
has none and the project keeps its own (tick "Don't ask again" to stop the question).

When the drag ends the plugin switches to **Printed** and goes quiet, so the region plays the
part instead of both playing it at once. If the song changes afterwards, the window says so:
drag again to print the new version, or press **Printed** to go back to **Live** and hear the
song from puLang. Delete the old region when you reprint.

## Reading a printed region's edits back

Edit the region in the DAW (move, add, delete or re-velocity notes), then bring the edits
into the song: press **Read edits** in the plugin's window, play the bars you changed, and
stop. While a part is printed the region plays through the plugin, so the plugin hears each
note on the tick it is written at. When playback stops it sends what it heard to
`pulang serve`, which compares it with what the song plays and keeps the difference as edits
in the song's `overrides.json`, the same edits `pulang pull` keeps from kaiDAW:

| In the region | Kept as |
|---|---|
| A note as the song has it | nothing |
| A note moved (up to an eighth), lengthened, re-velocitied, or given a new pitch at the same time | an edit of that note, at its location |
| A note of the song that was not heard | a deletion |
| A note the song does not have | a drawn note, in its section's clip |

Only the bars that were played are compared, so a whole song need not be played to read
one bar. Their note edits are rewritten from the reading, against the song's source: whatever
they said before, they now say exactly how the region differs from the source there, so
undoing a change in the region and reading it again leaves no edit behind. Notes near each
other are paired as a whole, so a transposed chord keeps its voices. A note the DAW restarts where playback begins (it chases held notes) and a note it
cuts where playback stops or a cycle turns are not read as edits. The window reports what
was kept. A song changed since the part was printed is refused: print again, then edit.

The song then has the edits: going back to Live plays them, and printing again prints them.
They are note edits, so they stay in `overrides.json` beside the song rather than in its
source, like the note edits `pulang pull` brings from kaiDAW.

Only notes are read back; controller lanes drawn in the region are not yet.

## Build and install

Needs Xcode and CMake. On macOS:

```sh
cmake -S plugin -B plugin/build -DCMAKE_BUILD_TYPE=Release
cmake --build plugin/build -j8
```

The build copies `puLang Live.component` into `~/Library/Audio/Plug-Ins/Components`. To use a
JUCE already on disk instead of downloading it, add
`-DFETCHCONTENT_SOURCE_DIR_JUCE=/path/to/JUCE` (JUCE 8.0.4).

Check it with Apple's validator:

```sh
auval -v aumi Plv1 Pulg
```

## Use it in Logic

1. Serve the song: `pulang serve song.py --offline` (port 8950).
2. Restart Logic once after installing, so it finds the new Audio Unit.
3. Make a software instrument track per part and name each after its part (`bass`,
   `piano`, ...). Load its instrument patch **first**: a Library patch replaces the whole
   channel strip, MIDI FX included.
4. In each track's MIDI FX slot choose **Audio Units › puLang › puLang Live**.
5. Set Logic's tempo to the song's, and press play. Edit `song.py` in any editor, save,
   and listen.

[`examples/neon_noir.py`](../examples/neon_noir.py) is set up for this: four parts, `piano`,
`bass`, `lead` and `brushes`, at 96 bpm. In Logic it was tried with Steinway Grand Piano,
Warm & Clear, Jazz Organ and the Roots kit. A drum part must use the General MIDI drum map
to play a Logic kit; the example songs in `examples/songs` use their own sampler's keys.

The plugin follows Logic's tempo. For a song with tempo changes, set Logic's tempo track to
match (or import the song's MIDI file once, from `pulang midi`, to get its tempo map).

## Tests

```sh
plugin/build/PulangPlayerTests_artefacts/Release/PulangPlayerTests
```

The player against a simulated host: timing to the sample, chasing into held notes,
stopping, cycles whether or not the host splits its block at the cycle's end, a new part
arriving mid-play, controller lanes, overlapping strikes of one key, and a stress run of
random locates, tempos and cycles that must leave no note sounding.

```sh
pulang serve song.py --offline &
plugin/build/PulangHostCheck_artefacts/Release/PulangHostCheck --part bass \
    --song song.py --from 'intro.chart("Dbmaj9 |' --to 'intro.chart("Ebmaj9 |'
```

Loads the installed Audio Unit as a DAW does, names its track, and plays it from a simulated
transport. It checks every note against the server's part (tick, pitch and velocity), a
cycle, and that no note is left sounding. With `--song` it also edits the song, times how
long the plugin takes to play the new version, and puts the file back. JUCE's AU host
reports each block's MIDI at the block's start, so the check uses 32-sample blocks and
matches within 2 ticks; the player's own sample accuracy is in the player tests.

## Tried in Logic

On Logic 12.4 (Intel): Logic validated and listed the plugin after a restart; each instance
followed its track's name; all four Neon Noir parts played through Logic's instruments (each
channel strip peaking between -11 and -8 dB) while Logic cycled; and an edit saved to the song
reached the playing plugin, recompiled in 0.36 s. A plugin that outlives one `pulang serve`
picks up the next server's song, because each compile is named by the song's path and file
times rather than a count.

Reading edits back was tried on the printed piano: with the region's Transpose at +2, a
reading of the whole song kept 90 edits, each the same note two semitones up, and the song
then played exactly what the region did; with Transpose back at 0, the next reading reported
no edits and left `overrides.json` empty. Reading a stretch from bar 4 kept edits for those
bars only.

Printing was tried the same way: dragging the piano's handle onto its track made a region
named `piano` from bar 1 to bar 14, the plugin switched itself to Printed, and the region
played the part through the Steinway at the level the plugin had (-8.8 dB peak). Logic
disables Bounce in a project with no regions, which is what a project played only through
puLang Live is; print a part and Bounce is available.

## Not yet

- A compose view in the plugin window, and previews: a pending edit in the compose page
  could play here before it is kept.
- Reading controller lanes (pitch bend, CCs) back from a printed region.
- Any recompile restarts the notes under the playhead, so a held chord is struck again
  when the song changes, even if that chord did not.
