// The sketch player's timing, without audio: a clock moved by hand and an output that
// writes down every note it is given. Run by tests/test_sketch_player.py (node --test).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { TimeMap, Player, defaultSound, drumKind } = require(path.join(__dirname, "../../pypulang/web/sketch.js"));

const PPQ = 960, BAR = 4 * PPQ;

/// A song at 120 bpm (a bar is 2 s): `parts` maps a name to [start, dur, pitch, vel] notes.
function song(parts, bars = 4, extra = {}) {
  const out = { ppq: PPQ, tempo: [[0, 120]], bars: [], phrases: [], end: bars * BAR, parts: {},
                form: [{ tag: "a#1", section: "a", start: 0, end: bars * BAR, firstBar: 1, bars, barTicks: BAR, marks: [], phrases: [0] }] };
  for (let i = 0; i < bars; i++) out.bars.push(i * BAR);
  out.phrases = [0];
  for (const [name, notes] of Object.entries(parts)) out.parts[name] = { role: "harmony", notes, controllers: {} };
  return { ...out, ...extra };
}

function rig(opts = {}) {
  const clock = { now: 0 };
  const notes = [];
  const output = { note: (part, sound, pitch, vel, t0, t1) => notes.push({ part, pitch, t0, t1 }), level() {}, silence() {} };
  const player = new Player({ clock: () => clock.now, output, ...opts });
  player.manual = true;   // no timers: the test steps it
  /// Move the clock to `t`, stepping the scheduler every 25 ms as the page's ticker does.
  const run = (t) => { while (clock.now < t) { clock.now = Math.min(t, clock.now + 0.025); player.step(); } };
  return { clock, notes, player, run };
}

const near = (a, b, eps = 1e-6) => Math.abs(a - b) < eps;

test("ticks and seconds through a tempo map", () => {
  const map = new TimeMap([[0, 120], [BAR, 60]], PPQ);
  assert.equal(map.seconds(PPQ), 0.5);
  assert.equal(map.seconds(BAR), 2);
  assert.equal(map.seconds(BAR + PPQ), 3);
  assert.ok(near(map.tick(3), BAR + PPQ));
  assert.ok(near(map.tick(1), 2 * PPQ));
  assert.equal(map.bpm(BAR + 1), 60);
});

test("notes are scheduled on the audio clock, a little ahead of it", () => {
  const { notes, player, run } = rig();
  player.load(song({ keys: [[0, 480, 60, 100], [PPQ, 480, 62, 100], [BAR, 480, 64, 100]] }));
  player.start(0);
  run(0.2);
  assert.deepEqual(notes.map((n) => n.pitch), [60]);   // only what the lookahead reaches
  run(2.5);
  assert.deepEqual(notes.map((n) => n.pitch), [60, 62, 64]);
  const t0 = notes[0].t0;
  assert.ok(near(notes[1].t0 - t0, 0.5));
  assert.ok(near(notes[2].t0 - t0, 2));
  assert.ok(near(notes[0].t1 - notes[0].t0, 0.25));
});

test("a loop turns on the beat and plays its notes again", () => {
  const { notes, player, run } = rig();
  player.load(song({ keys: [[0, 480, 60, 100], [BAR, 480, 64, 100], [2 * BAR, 480, 67, 100]] }));
  player.setLoop(0, 2 * BAR);
  player.start(0);
  run(8.1);   // a two-bar loop is 4 s at 120 bpm
  assert.deepEqual(notes.map((n) => n.pitch), [60, 64, 60, 64, 60]);
  const t0 = notes[0].t0;
  assert.ok(near(notes[2].t0 - t0, 4));
  assert.ok(near(notes[4].t0 - t0, 8));
});

test("a note held over the loop's end is cut there", () => {
  const { notes, player, run } = rig();
  player.load(song({ pad: [[BAR, 3 * BAR, 60, 100]] }));
  player.setLoop(0, 2 * BAR);
  player.start(0);
  run(3);
  assert.ok(near(notes[0].t1 - notes[0].t0, 2));
});

test("an edit lands at the next bar, and the bars already played change next pass", () => {
  const { notes, player, run } = rig();
  const before = song({ keys: [[0, 480, 60, 100], [BAR, 480, 64, 100]] });
  const after = song({ keys: [[0, 480, 62, 100], [BAR, 480, 65, 100]] });
  player.load(before);
  player.setLoop(0, 2 * BAR);
  player.start(0);
  run(0.6);                          // into bar 1
  const landing = player.load(after, [{ part: "keys", bars: [[1, 2]] }]);
  assert.equal(landing, BAR);        // the next bar
  run(8.5);
  // bar 1 as it was, then bar 2 new, then the whole loop new
  assert.deepEqual(notes.map((n) => n.pitch), [60, 65, 62, 65, 62]);
});

test("an edit can wait for the loop to come round", () => {
  const { notes, player, run } = rig();
  player.swap = "loop";
  player.load(song({ keys: [[0, 480, 60, 100], [BAR, 480, 64, 100]] }));
  player.setLoop(0, 2 * BAR);
  player.start(0);
  run(0.6);
  assert.equal(player.load(song({ keys: [[0, 480, 62, 100], [BAR, 480, 65, 100]] })), 0);
  run(8.5);
  assert.deepEqual(notes.map((n) => n.pitch), [60, 64, 62, 65, 62]);
});

test("an edit can wait for the next phrase", () => {
  const { notes, player, run } = rig();
  player.swap = "phrase";
  const make = (p) => song({ keys: [0, 1, 2, 3, 4, 5].map((b) => [b * BAR, 480, p + b, 100]) }, 6, { phrases: [0, 4 * BAR] });
  player.load(make(60));
  player.start(0);
  run(0.6);
  assert.equal(player.load(make(70)), 4 * BAR);
  run(11.5);
  assert.deepEqual(notes.map((n) => n.pitch), [60, 61, 62, 63, 74, 75]);
});

test("a chord held through an edit is not struck again", () => {
  const { notes, player, run } = rig();
  const held = [0, 2 * BAR, 60, 100];
  player.load(song({ pad: [held], keys: [[0, 480, 72, 100]] }));
  player.start(0);
  run(0.6);
  player.load(song({ pad: [held], keys: [[0, 480, 72, 100], [BAR, 480, 74, 100]] }));
  run(3);
  assert.deepEqual(notes.filter((n) => n.part === "pad").length, 1);
  assert.deepEqual(notes.filter((n) => n.part === "keys").map((n) => n.pitch), [72, 74]);
});

test("before play, a new version is taken at once", () => {
  const { player } = rig();
  player.load(song({ keys: [[0, 480, 60, 100]] }));
  assert.equal(player.load(song({ keys: [[0, 480, 61, 100]] })), null);
  assert.equal(player.song.parts.keys.notes[0][2], 61);
});

test("starting inside a held note plays the rest of it", () => {
  const { notes, player, run } = rig();
  player.load(song({ pad: [[0, 2 * BAR, 60, 100]] }));
  player.start(BAR);
  run(0.1);
  assert.equal(notes.length, 1);
  assert.ok(near(notes[0].t1 - notes[0].t0, 2));
});

test("stop goes back to where play began; playing once stops by itself", () => {
  const { player, run, clock } = rig();
  player.load(song({ keys: [[0, 480, 60, 100]] }));
  player.start(BAR);
  run(1);
  player.stop();
  assert.equal(player.position, BAR);
  player.until = 2 * BAR;
  player.start(BAR);
  run(clock.now + 2.5);
  assert.equal(player.playing, false);
  assert.equal(player.position, BAR);
});

test("a muted part is not played; a soloed part is all that is", () => {
  const { notes, player, run, clock } = rig();
  player.load(song({ keys: [[0, 480, 60, 100]], bass: [[0, 480, 36, 100]], lead: [[0, 480, 72, 100]] }));
  player.setMix(["bass"], []);
  player.start(0);
  run(0.2);
  assert.deepEqual(notes.map((n) => n.part).sort(), ["keys", "lead"]);
  player.stop();
  notes.length = 0;
  player.setMix([], ["lead"]);
  player.start(0);
  run(clock.now + 0.2);
  assert.deepEqual(notes.map((n) => n.part), ["lead"]);
});

test("the playhead follows the clock, and wraps with the loop", () => {
  const { player, run, clock } = rig();
  player.load(song({ keys: [[0, 480, 60, 100]] }));
  player.setLoop(0, BAR);
  player.start(0);
  run(1.06);
  assert.ok(Math.abs(player.tickNow() - PPQ * 2) < 2);
  run(2.56);
  assert.ok(Math.abs(player.tickNow() - PPQ) < 2, `tick ${player.tickNow()} at ${clock.now}`);
});

test("a part's sound comes from its role and name", () => {
  assert.equal(defaultSound("bass", "bass"), "bass");
  assert.equal(defaultSound("sub", "bass"), "sub");
  assert.equal(defaultSound("pad", "harmony"), "pad");
  assert.equal(defaultSound("trumpet", "melody"), "brass");
  assert.equal(defaultSound("piano", "harmony"), "keys");
  assert.equal(defaultSound("lead", "melody"), "lead");
  assert.equal(defaultSound("x", "melody"), "lead");
  assert.equal(defaultSound("hats", "rhythm"), "drums");
  assert.equal(drumKind("kick", 60), "kick");
  assert.equal(drumKind("hat", 46), "openhat");
  assert.equal(drumKind("pedal", 44), "pedal");
  assert.equal(drumKind("drums", 38), "snare");
  assert.equal(drumKind("brushes", 38), "brush");
  assert.equal(drumKind("tom_high", 50), "tom3");
});
