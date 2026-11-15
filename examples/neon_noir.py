"""
Neon Noir: a short original jazz-pop sketch, swung, 96 bpm, A minor.

Style nods: the IVmaj7-III7-vim7-vm7 I7 progression, altered dominants, brushes and
upright bass, and a noir bII to i(maj9) ending. The melody is original.

It began as a script that wrote a MIDI file, and keeps that script's shape: hand-written
voicings, comping figures, a walking bass and the melody as tables, all placed in beats
with the swing written in. `track.events` hands them to puLang as they are, so the song
plays note for note as it did, through `pulang serve` and the puLang Live plugin:

    pulang serve examples/neon_noir.py --offline

and in Logic, a software instrument track per part (piano, bass, lead, brushes), each
with puLang Live in its MIDI FX slot. Brushes uses the General MIDI drum map.
"""

from pypulang import *
from pypulang.compiler.passes.perform import Humanize

BPM = 96
T = 2 / 3  # a swung eighth: the off-beat lands two-thirds through the beat


def at(b, beat):
    """The beat, counted from the song's start, of a 1-based bar and a beat in it."""
    return (b - 1) * 4 + beat


def placed(events):
    """Events in beats, as note values for `track.events` (a quarter note is 1/4)."""
    return [(start / 4, dur / 4, pitch, vel) for start, dur, pitch, vel in events]


# ---------------------------------------------------------------- harmony / piano
FMAJ9 = [57, 60, 64, 67]
FMAJ9_HI = [60, 64, 67, 69]
E7S9 = [56, 62, 67, 71]
E7B9 = [56, 62, 65, 71]
AM9 = [60, 64, 67, 71]
GM9 = [58, 62, 65, 69]
C7B9 = [58, 61, 64, 69]
D9 = [54, 60, 64, 69]
DM9 = [53, 60, 64, 69]
BBMAJ7S11 = [62, 65, 69, 76]
AMMAJ9 = [57, 60, 64, 68, 71, 76]

piano = []


def chord(start, dur, notes, vel, roll=0.0):
    # The top of the voicing a little louder than the bottom
    for i, n in enumerate(notes):
        piano.append((start + i * roll, dur, n, vel - (len(notes) - i)))


def charleston(b, notes):
    chord(at(b, 0), 1.0, notes, 74)
    chord(at(b, 1 + T), 1.2, notes, 66)


def push(b, notes):
    chord(at(b, 1), 0.6, notes, 64)
    chord(at(b, 2 + T), 1.3, notes, 72)


def split(b, first, second):
    chord(at(b, 0), 1.4, first, 72)
    chord(at(b, 1 + T), 2.2, second, 70)


charleston(1, FMAJ9)
push(2, E7S9)
charleston(3, FMAJ9)
push(4, E7B9)
charleston(5, AM9)
split(6, GM9, C7B9)
charleston(7, FMAJ9_HI)
push(8, E7S9)
split(9, AM9, D9)
split(10, DM9, E7B9)
chord(at(11, 0), 2.0, BBMAJ7S11, 92, roll=0.03)
chord(at(11, 2), 6.0, AMMAJ9, 88, roll=0.06)

# ---------------------------------------------------------------- walking bass
bass = []
WALK = {
    3: [41, 45, 48, 41],
    4: [40, 44, 47, 46],
    5: [45, 52, 48, 44],
    6: [43, 46, 48, 40],
    7: [41, 36, 38, 39],
    8: [40, 47, 50, 44],
    9: [45, 48, 50, 49],
    10: [50, 45, 40, 35],
}
# The intro in two
for b, notes in (
    (1, [(0, 2, 41), (2, 1, 36), (3, 1, 39)]),
    (2, [(0, 2, 40), (2, 1, 47), (3, 1, 42)]),
):
    for beat, dur, n in notes:
        bass.append((at(b, beat), dur * 0.92, n, 92 if beat == 0 else 84))
for b, notes in WALK.items():
    for i, n in enumerate(notes):
        bass.append((at(b, i), 0.9, n, 96 if i == 0 else 86 + (i % 2) * 4))
# Swung ghost pickups into a few bars
for b, n in ((4, 46), (6, 41), (8, 45)):
    bass.append((at(b, 2 + T + 1), 0.25, n, 55))
bass.append((at(11, 0), 1.9, 34, 104))
bass.append((at(11, 2), 6.0, 33, 100))

# ---------------------------------------------------------------- lead melody (up to F5, for a Mellotron)
lead = []
MELODY = {
    2: [(3, T, 64), (3 + T, 1 / 3, 67)],
    3: [(0, 1.5, 69), (1 + T, 1 / 3, 67), (2, T, 69), (2 + T, 4 / 3, 72)],
    4: [(0, T, 71), (T, 1 / 3, 68), (1, 1, 65), (2, 2, 64)],
    5: [(1 + T, 1 / 3, 72), (2, T, 71), (2 + T, 1 / 3, 69), (3, T, 67), (3 + T, 1 / 3, 64)],
    6: [(0, 1.5, 65), (1 + T, 1 / 3, 67), (2, T, 70), (2 + T, 4 / 3, 68)],
    7: [(0, T, 69), (T, 1 / 3, 72), (1, 1, 76), (2, T, 74), (2 + T, 1 / 3, 72), (3, 1, 69)],
    8: [(0, 1, 77), (1, T, 76), (1 + T, 1 / 3, 74), (2, T, 71), (2 + T, 1 / 3, 68), (3, 1, 64)],
    9: [(0, 1, 69), (1, T, 72), (1 + T, 1 / 3, 71), (2, 1, 66), (3, T, 69), (3 + T, 1 / 3, 72)],
    10: [
        (0, T, 74),
        (T, 1 / 3, 72),
        (1, T, 69),
        (1 + T, 1 / 3, 65),
        (2, T, 68),
        (2 + T, 1 / 3, 65),
        (3, T, 71),
        (3 + T, 1 / 3, 74),
    ],
    11: [(0, 2, 76), (2, 6, 71)],
}
for b, notes in MELODY.items():
    for beat, dur, n in notes:
        accent = 96 if beat in (0, 1, 2, 3) else 84
        lead.append((at(b, beat) + 0.02, dur * 0.95, n, accent))  # a hair behind the beat

# ---------------------------------------------------------------- brushes (General MIDI drums)
KICK, XSTICK, SNARE, PEDAL_HAT, CRASH, RIDE = 36, 37, 38, 44, 49, 51
drums = []


def hit(b, beat, n, v, dur=0.25):
    drums.append((at(b, beat), dur, n, v))


RIDE_PATTERN = [(0, 78), (1, 92), (1 + T, 62), (2, 80), (3, 92), (3 + T, 62)]
for b in (1, 2):
    for beat, v in RIDE_PATTERN:
        hit(b, beat, RIDE, v - 18)
    hit(b, 1, PEDAL_HAT, 68)
    hit(b, 3, PEDAL_HAT, 68)
    hit(b, 3, XSTICK, 58)
COMPING = {
    4: [(2 + T, 48)],
    5: [(3 + T, 55)],
    6: [(1 + T, 50), (3 + T, 58)],
    7: [(2 + T, 45)],
    8: [(T, 50), (3, 52)],
    9: [(1 + T, 55), (3 + T, 60)],
}
for b in range(3, 10):
    for beat, v in RIDE_PATTERN:
        hit(b, beat, RIDE, v)
    hit(b, 1, PEDAL_HAT, 72)
    hit(b, 3, PEDAL_HAT, 72)
    hit(b, 0, KICK, 40)
    hit(b, 2, KICK, 38)
    for beat, v in COMPING.get(b, []):
        hit(b, beat, SNARE, v)
for beat, v in ((0, 78), (1, 92), (1 + T, 62)):
    hit(10, beat, RIDE, v)
for i, v in enumerate((50, 55, 62, 70, 80, 95)):  # a triplet fill
    hit(10, 2 + i / 3, SNARE, v)
hit(10, 3 + T, KICK, 85)
for beat, v in ((0, 104), (2, 112)):
    hit(11, beat, CRASH, v, dur=4)
    hit(11, beat, KICK, v - 6)

# ---------------------------------------------------------------- the song
with piece(tempo=BPM, key="A minor", title="Neon Noir") as song:
    # A thirteenth bar lets the rolled last chord ring out
    head = song.section("head", bars=13)
    head.chart(
        "Fmaj9 | E7#9 | Fmaj9 | E7b9 | Am9 | Gm9 C7b9 | Fmaj9 | E7#9 "
        "| Am9 D9 | Dm9 E7b9 | Bbmaj7#11 Am(maj9) | Am(maj9) | Am(maj9)"
    )
    head.track("piano", role=Role.HARMONY).events(placed(piano))
    head.track("bass", role=Role.BASS).events(placed(bass))
    head.track("lead", role=Role.MELODY).events(placed(lead))
    head.track("brushes", role=Role.RHYTHM).events(placed(drums))
    song.form([head])

# The script's timing and velocity jitter, now repeatable: ticks are 1/960 of a beat
pipeline = {
    "event": [
        Humanize(timing=12, velocity=5, seed="piano", tracks=("piano",)),
        Humanize(timing=8, velocity=4, seed="bass", tracks=("bass",)),
        Humanize(timing=10, velocity=4, seed="lead", tracks=("lead",)),
        Humanize(timing=8, velocity=6, seed="brushes", tracks=("brushes",)),
    ]
}
