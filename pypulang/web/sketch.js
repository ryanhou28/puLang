/*
  The sketch player: just enough to hear what you wrote, in a browser.

  It plays the song `pulang serve` serves at /live/song (pypulang/live.py): every
  part's notes in ticks, the tempo map, the bars and phrases. The song says nothing
  about sound, so each part is played by a small synth chosen by its role and name
  (a bass part plays "bass", a rhythm part "drums" on the General MIDI map), unless
  the listener picked another in the page; those picks are kept in the song's
  sketch.json, never in the song.

  It keeps its own time. A scheduler looks a little ahead of the audio clock and
  schedules the notes in that window, bar by bar, so a loop turns on the beat and a
  new version of the song is swapped in on a boundary: the next bar, the next
  phrase, or the next pass of the loop, whichever the session asks. Notes already
  sounding are left to ring, so an edit never restarts a held chord.

  The timing core (TimeMap, Player) runs without audio: give the Player a clock and
  an output and drive step() by hand, as the tests do (tests/test_sketch_player.py).
*/
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Sketch = api;
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // ---------------------------------------------------------------- time

  /// Ticks to seconds and back through a tempo map of steps: [[tick, bpm], ...].
  class TimeMap {
    constructor(tempo, ppq) {
      this.ppq = ppq;
      this.points = tempo && tempo.length ? tempo.slice().sort((a, b) => a[0] - b[0]) : [[0, 120]];
      if (this.points[0][0] > 0) this.points.unshift([0, this.points[0][1]]);
      this.secs = [];
      let s = 0;
      for (let i = 0; i < this.points.length; i++) {
        if (i) s += ((this.points[i][0] - this.points[i - 1][0]) / ppq) * (60 / this.points[i - 1][1]);
        this.secs.push(s);
      }
    }
    _at(tick) {
      let lo = 0, hi = this.points.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (this.points[mid][0] <= tick) lo = mid; else hi = mid - 1;
      }
      return lo;
    }
    seconds(tick) {
      const i = this._at(tick);
      return this.secs[i] + ((tick - this.points[i][0]) / this.ppq) * (60 / this.points[i][1]);
    }
    tick(seconds) {
      let lo = 0, hi = this.secs.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (this.secs[mid] <= seconds) lo = mid; else hi = mid - 1;
      }
      return this.points[lo][0] + ((seconds - this.secs[lo]) * this.points[lo][1] / 60) * this.ppq;
    }
    bpm(tick) { return this.points[this._at(tick)][1]; }
  }

  function lowerBound(sorted, x) {
    let lo = 0, hi = sorted.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (sorted[mid] < x) lo = mid + 1; else hi = mid; }
    return lo;
  }
  /// The first value in a sorted list above `x`, or Infinity.
  function after(sorted, x) {
    let lo = 0, hi = sorted.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (sorted[mid] <= x) lo = mid + 1; else hi = mid; }
    return lo < sorted.length ? sorted[lo] : Infinity;
  }

  // ---------------------------------------------------------------- sounds by role

  const SOUNDS = ["keys", "pad", "pluck", "organ", "bell", "brass", "strings", "lead", "bass", "sub", "drums", "off"];

  // A part's name says more than its role about what it is; the role decides the rest
  const NAMED = [
    ["sub", "sub"], ["bass", "bass"], ["pad", "pad"], ["choir", "pad"], ["riser", "pad"],
    ["string", "strings"], ["violin", "strings"], ["cello", "strings"], ["organ", "organ"],
    ["pluck", "pluck"], ["arp", "pluck"], ["guitar", "pluck"], ["bell", "bell"], ["vib", "bell"],
    ["glock", "bell"], ["celest", "bell"], ["marimba", "bell"], ["brass", "brass"],
    ["trumpet", "brass"], ["horn", "brass"], ["bone", "brass"], ["sax", "lead"], ["flute", "lead"],
    ["lead", "lead"], ["piano", "keys"], ["keys", "keys"], ["rhodes", "keys"], ["chord", "keys"],
  ];
  const BY_ROLE = { melody: "lead", bass: "bass", harmony: "keys", rhythm: "drums" };

  function defaultSound(name, role) {
    if (role === "rhythm") return "drums";
    const n = String(name).toLowerCase();
    for (const [word, sound] of NAMED) if (n.includes(word)) return sound;
    return BY_ROLE[role] || "keys";
  }

  // General MIDI's drum map, and the kit pieces a part's name can stand for
  const GM = {
    35: "kick", 36: "kick", 37: "rim", 38: "snare", 39: "clap", 40: "snare", 41: "tom1",
    42: "hat", 43: "tom1", 44: "pedal", 45: "tom2", 46: "openhat", 47: "tom2", 48: "tom3",
    49: "crash", 50: "tom3", 51: "ride", 52: "crash", 53: "ridebell", 54: "tamb", 55: "crash",
    56: "cowbell", 57: "crash", 59: "ride", 69: "shaker", 70: "shaker", 75: "rim", 76: "rim",
    77: "rim", 82: "shaker",
  };
  const PIECES = [
    ["kick", "kick"], ["snare", "snare"], ["clap", "clap"], ["xstick", "rim"], ["rim", "rim"],
    ["stick", "rim"], ["pedal", "pedal"], ["hat", "hat"], ["ride", "ride"], ["crash", "crash"],
    ["cymbal", "crash"], ["impact", "crash"], ["shaker", "shaker"], ["tamb", "tamb"],
    ["cowbell", "cowbell"], ["perc", "shaker"], ["tom", "tom"],
  ];

  function drumKind(name, pitch) {
    const n = String(name).toLowerCase();
    const gm = GM[pitch];
    for (const [word, kind] of PIECES) {
      if (!n.includes(word)) continue;
      if (kind === "hat" && (gm === "openhat" || gm === "pedal")) return gm;
      if (kind === "tom") return gm && gm.startsWith("tom") ? gm : "tom2";
      return kind;
    }
    if (gm === "snare" && n.includes("brush")) return "brush";
    return gm || "shaker";
  }

  // ---------------------------------------------------------------- the song as played

  function prepare(song) {
    const parts = {};
    let last = 0;
    for (const [name, p] of Object.entries(song.parts || {})) {
      const notes = p.notes || [];
      let longest = 0;
      for (const n of notes) { longest = Math.max(longest, n[1]); last = Math.max(last, n[0] + n[1]); }
      const lanes = p.controllers || {};
      const bend = lanes.pitchbend || [], level = lanes.cc11 || lanes.cc7 || [];
      parts[name] = {
        name, role: p.role, notes, longest,
        starts: notes.map((n) => n[0]),
        bend, bendTimes: bend.map((b) => b[0]),
        level, levelTimes: level.map((l) => l[0]),
      };
    }
    const bars = song.bars && song.bars.length ? song.bars : [0];
    const end = Math.max(song.end || 0, last);
    return {
      raw: song, ppq: song.ppq || 960, map: new TimeMap(song.tempo, song.ppq || 960), parts,
      bars, barSet: new Set(bars), end,
      phraseSet: new Set(song.phrases || []),
      sectionSet: new Set((song.form || []).map((f) => f.start)),
      sectionStarts: (song.form || []).map((f) => f.start),
      phrases: song.phrases || [],
    };
  }

  /// The value a controller lane holds at a tick: the last point at or before it.
  function heldAt(lane, tick, rest) {
    let value = rest;
    for (const [t, v] of lane) { if (t <= tick) value = v; else break; }
    return value;
  }

  // ---------------------------------------------------------------- the player

  class Player {
    /**
     * opts.clock: () => seconds, the audio clock (default: the AudioContext's)
     * opts.output: where notes go (default: WebAudio voices, made on unlock())
     * opts.lookahead: seconds scheduled ahead of the clock
     */
    constructor(opts = {}) {
      this.clock = opts.clock || null;
      this.output = opts.output || null;
      this.lookahead = opts.lookahead || 0.15;
      this.ctx = null;
      this.song = null;          // what plays now
      this.next = null;          // a newer song waiting for its boundary: {song, changes}
      this.playing = false;
      this.position = 0;         // where play starts from
      this.startedAt = 0;        // where the current play began (stop goes back to it)
      this.loop = null;          // [from, to] in ticks
      this.until = null;         // a tick to stop at, playing once
      this.swap = "bar";         // where a new version lands: bar, phrase, loop, now
      this.mute = new Set();
      this.solo = new Set();
      this.sounds = {};          // part -> sound, where the listener chose one
      this.cursor = 0;           // scheduled up to this tick...
      this.cursorTime = 0;       // ...which sounds at this clock time
      this.anchors = [];         // [{time, tick}]: where each scheduled stretch began
      this.handlers = {};
      this.timer = null;
    }

    on(event, fn) { (this.handlers[event] = this.handlers[event] || []).push(fn); return this; }
    emit(event, data) { for (const fn of this.handlers[event] || []) fn(data); }

    /// Make (or wake) the audio. Must be called from a click or a key press the first time.
    unlock() {
      if (this.output && this.clock) return true;
      const AC = typeof window !== "undefined" && (window.AudioContext || window.webkitAudioContext);
      if (!AC) return false;
      if (!this.ctx) {
        this.ctx = new AC({ latencyHint: "interactive" });
        this.output = new Voices(this.ctx);
        this.clock = () => this.ctx.currentTime;
        this.output.audible = (name) => this.audible(name);
        this.applyMix();
      }
      if (this.ctx.state !== "running") this.ctx.resume();
      return this.ctx.state === "running";
    }
    get running() { return !this.ctx || this.ctx.state === "running"; }

    // -- the song ---------------------------------------------------------------------

    /// A new version of the song. Before play, or with swap "now", it is taken at once;
    /// while playing, at the next boundary the session's swap names.
    load(raw, changes) {
      const song = prepare(raw);
      if (!this.song || !this.playing || this.swap === "now") {
        this.song = song; this.next = null;
        this.emit("swap", { song: raw, changes, at: this.playing ? this.cursor : null });
        return null;
      }
      this.next = { song, raw, changes };
      const landing = this.landing();
      this.emit("pending", { changes, at: landing });
      return landing;
    }

    /// Where a waiting version will start playing, in ticks.
    landing() {
      if (!this.next || !this.song) return null;
      const s = this.song, c = this.cursor;
      const loopEnd = this.loop && c < this.loop[1] ? this.loop[1] : Infinity;
      const wrapTo = loopEnd < Infinity ? this.loop[0] : null;
      let at = Infinity;
      if (this.swap === "bar") at = after(s.bars, c);
      else if (this.swap === "phrase") at = after(s.phrases, c);
      else if (this.swap === "loop" && !this.loop) at = after(s.sectionStarts, c);
      if (at === Infinity || at >= loopEnd) return wrapTo ?? (at === Infinity ? null : at);
      return at;
    }

    _adopt() {
      const next = this.next;
      this.next = null;
      this.song = next.song;
      this.emit("swap", { song: next.raw, changes: next.changes, at: this.cursor });
    }

    _boundary(tick, pass) {
      if (!this.next) return;
      const s = this.song;
      if (pass || this.swap === "bar" || this.swap === "now"
        || (this.swap === "phrase" && s.phraseSet.has(tick))
        || (this.swap === "loop" && !this.loop && s.sectionSet.has(tick))) this._adopt();
    }

    // -- transport --------------------------------------------------------------------

    start(at) {
      if (!this.song || !this.clock) return false;
      if (this.next) this._adopt();
      this.startedAt = Math.max(0, Math.round(at ?? this.position));
      this.position = this.startedAt;
      this.cursor = this.startedAt;
      this.cursorTime = this.clock() + 0.06;
      this.anchors = [{ time: this.cursorTime, tick: this.cursor }];
      this.playing = true;
      this._levels(this.cursor, this.cursorTime);
      this._chase(this.cursor, this.cursorTime);
      this._tick();
      this.emit("state", this.state());
      return true;
    }

    stop() {
      if (!this.playing) return;
      this.playing = false;
      this._untick();
      if (this.output) this.output.silence(this.clock());
      this.position = this.startedAt;
      this.until = null;
      this.emit("state", this.state());
    }

    toggle() { if (this.playing) this.stop(); else this.start(); }

    setLoop(from, to) {
      this.loop = from === null || from === undefined ? null : [Math.round(from), Math.round(to)];
      this.emit("state", this.state());
    }

    state() {
      return { playing: this.playing, position: this.position, loop: this.loop, swap: this.swap,
               pending: !!this.next, landing: this.landing() };
    }

    // -- the mix ----------------------------------------------------------------------

    audible(name) { return this.solo.size ? this.solo.has(name) : !this.mute.has(name); }
    soundFor(part) { return this.sounds[part.name] || defaultSound(part.name, part.role); }
    setMix(mute, solo, sounds) {
      this.mute = new Set(mute || []);
      this.solo = new Set(solo || []);
      if (sounds) this.sounds = { ...sounds };
      this.applyMix();
    }
    applyMix() {
      if (!this.output || !this.output.bus || !this.song) return;
      for (const name of Object.keys(this.song.parts)) this.output.bus(name).setAudible(this.audible(name), this.clock());
    }

    /// The tick sounding now, for a playhead.
    tickNow() {
      if (!this.playing || !this.song || !this.clock) return this.position;
      const latency = this.ctx ? (this.ctx.outputLatency || this.ctx.baseLatency || 0) : 0;
      const now = this.clock() - latency;
      let a = null;
      for (let i = this.anchors.length - 1; i >= 0; i--) if (this.anchors[i].time <= now) { a = this.anchors[i]; break; }
      if (!a) return this.anchors.length ? this.anchors[0].tick : this.cursor;
      const map = this.song.map;
      return Math.round(map.tick(map.seconds(a.tick) + (now - a.time)));
    }

    // -- scheduling -------------------------------------------------------------------

    _tick() {
      if (this.timer || typeof setInterval === "undefined" || this.manual) return;
      this.timer = makeTicker(() => this.step(), 25);
      this.timer.start();
    }
    _untick() { if (this.timer) { this.timer.stop(); this.timer = null; } }

    /// Schedule everything up to the clock plus the lookahead.
    step() {
      if (!this.playing || !this.song) return;
      const hidden = typeof document !== "undefined" && document.hidden;
      const horizon = this.clock() + (hidden ? Math.max(1.0, this.lookahead) : this.lookahead);
      for (let guard = 0; this.playing && this.cursorTime < horizon && guard < 256; guard++) {
        const s = this.song, map = s.map, c = this.cursor;
        let end = after(s.bars, c);
        if (this.loop && c < this.loop[1]) end = Math.min(end, this.loop[1]);
        if (this.until !== null && c < this.until) end = Math.min(end, this.until);
        if (c < s.end) end = Math.min(end, s.end);
        const reach = Math.ceil(map.tick(map.seconds(c) + (horizon - this.cursorTime)));
        end = Math.min(end, Math.max(c + 1, reach));
        this._schedule(c, end, this.cursorTime);
        this.cursorTime += map.seconds(end) - map.seconds(c);
        this.cursor = end;
        this.anchors.push({ time: this.cursorTime, tick: end });
        // A loop turns at its end, or at the song's end when it reaches past it
        if (this.loop && (end === this.loop[1] || (end >= s.end && end < this.loop[1]))) { this._wrap(); continue; }
        if ((this.until !== null && end >= this.until) || end >= s.end) { this._finish(); break; }
        if (s.barSet.has(end)) this._boundary(end, false);
      }
      const keep = this.clock() - 4;
      while (this.anchors.length > 2 && this.anchors[1].time < keep) this.anchors.shift();
    }

    _wrap() {
      const from = this.loop[0];
      this._boundary(from, true);
      this.cursor = from;
      this.anchors.push({ time: this.cursorTime, tick: from });
      this._levels(from, this.cursorTime);
      this._chase(from, this.cursorTime);
      this.emit("pass", { at: from });
    }

    _finish() {
      const when = this.cursorTime;
      this.playing = false;
      this._untick();
      this.position = this.startedAt;
      this.until = null;
      const done = () => this.emit("state", this.state());
      if (typeof setTimeout !== "undefined" && this.clock && !this.manual) {
        setTimeout(done, Math.max(0, (when - this.clock()) * 1000));
      } else done();
    }

    _schedule(a, b, timeAtA) {
      const s = this.song, map = s.map, out = this.output;
      if (!out) return;
      const base = map.seconds(a);
      const at = (tick) => timeAtA + map.seconds(tick) - base;
      const cut = Math.min(this.loop && a < this.loop[1] ? this.loop[1] : Infinity,
                           this.until !== null && a < this.until ? this.until : Infinity);
      for (const p of Object.values(s.parts)) {
        if (!this.audible(p.name)) continue;
        const sound = this.soundFor(p);
        if (sound === "off") continue;
        for (let i = lowerBound(p.levelTimes, a); i < p.level.length && p.level[i][0] < b; i++) out.level(p.name, at(p.level[i][0]), p.level[i][1]);
        for (let i = lowerBound(p.starts, a); i < p.notes.length && p.notes[i][0] < b; i++) {
          const [start, dur, pitch, vel] = p.notes[i];
          const stop = Math.max(start + 1, Math.min(start + dur, cut));
          out.note(p.name, sound, pitch, vel, at(start), at(stop), this._bends(p, start, stop, at));
        }
      }
    }

    /// Start the notes a jump lands in the middle of, for what is left of them.
    _chase(tick, time) {
      const s = this.song, map = s.map, out = this.output;
      if (!out) return;
      const base = map.seconds(tick);
      const at = (t) => time + map.seconds(t) - base;
      const cut = this.loop && tick < this.loop[1] ? this.loop[1] : Infinity;
      for (const p of Object.values(s.parts)) {
        const sound = this.soundFor(p);
        if (!this.audible(p.name) || sound === "off" || sound === "drums") continue;
        for (let i = lowerBound(p.starts, tick - p.longest); i < p.notes.length && p.notes[i][0] < tick; i++) {
          const [start, dur, pitch, vel] = p.notes[i];
          const end = Math.min(start + dur, cut);
          if (end > tick + p.notes[i][1] * 0.1 && end - tick > 60) out.note(p.name, sound, pitch, vel, time, at(end), this._bends(p, tick, end, at));
        }
      }
    }

    _levels(tick, time) {
      if (!this.output) return;
      for (const p of Object.values(this.song.parts)) if (p.level.length) this.output.level(p.name, time, heldAt(p.level, tick, 1));
    }

    /// A note's pitch bend, as [[time, cents], ...] from its start: none when the part has no lane.
    _bends(p, start, end, at) {
      if (!p.bend.length) return null;
      const first = lowerBound(p.bendTimes, start + 1);
      const out = [[at(start), first > 0 ? (p.bend[first - 1][1] - 0.5) * 400 : 0]];
      for (let i = first; i < p.bend.length && p.bend[i][0] < end; i++) out.push([at(p.bend[i][0]), (p.bend[i][1] - 0.5) * 400]);
      return out.length === 1 && out[0][1] === 0 ? null : out;
    }
  }

  /// A steady tick for the scheduler, from a worker when it can be: a page's own timers
  /// slow to once a second when its window is hidden behind the editor.
  function makeTicker(fn, ms) {
    try {
      const src = `let id=null;onmessage=(e)=>{if(e.data==="start"){if(!id)id=setInterval(()=>postMessage(0),${ms});}else{clearInterval(id);id=null;}};`;
      const url = URL.createObjectURL(new Blob([src], { type: "text/javascript" }));
      const worker = new Worker(url);
      worker.onmessage = fn;
      return { start: () => worker.postMessage("start"), stop: () => { worker.postMessage("stop"); worker.terminate(); URL.revokeObjectURL(url); } };
    } catch {
      let id = null;
      return { start: () => { if (!id) id = setInterval(fn, ms); }, stop: () => { clearInterval(id); id = null; } };
    }
  }

  // ---------------------------------------------------------------- WebAudio voices

  const hz = (p) => 440 * Math.pow(2, (p - 69) / 12);
  const amp = (vel) => Math.pow(Math.max(1, vel) / 127, 1.6);

  // How loud each sound sits, and how much of it goes to the room
  // (measured by rendering each offline: chords near -19 dB RMS, a lead a little above)
  const LEVEL = { keys: 0.32, pad: 0.16, pluck: 0.35, organ: 0.31, bell: 0.3, brass: 0.2, strings: 0.15,
                  lead: 0.36, bass: 0.35, sub: 0.27, drums: 1.1 };
  const ROOM = { keys: 0.18, pad: 0.35, pluck: 0.2, organ: 0.12, bell: 0.3, brass: 0.15, strings: 0.3,
                 lead: 0.15, bass: 0, sub: 0, drums: 0.07 };

  class Voices {
    constructor(ctx) {
      this.ctx = ctx;
      this.limiter = ctx.createDynamicsCompressor();
      this.limiter.threshold.value = -8; this.limiter.ratio.value = 6;
      this.limiter.attack.value = 0.003; this.limiter.release.value = 0.15;
      this.master = ctx.createGain(); this.master.gain.value = 0.8;
      this.master.connect(this.limiter).connect(ctx.destination);
      this.room = ctx.createConvolver();
      this.room.buffer = roomImpulse(ctx, 1.6);
      const wet = ctx.createGain(); wet.gain.value = 0.5;
      this.room.connect(wet).connect(this.master);
      this.noise = noiseBuffer(ctx);
      this.buses = new Map();
      this.live = new Set();
      this.audible = () => true;
    }

    bus(name) {
      let b = this.buses.get(name);
      if (!b) {
        const c = this.ctx;
        const level = c.createGain();       // the part's expression lane
        const gate = c.createGain();        // mute and solo
        level.connect(gate).connect(this.master);
        const send = c.createGain(); send.gain.value = 0;
        gate.connect(send).connect(this.room);
        b = { input: level, level, gate, send, sound: null,
              setAudible: (on, t) => gate.gain.setTargetAtTime(on ? 1 : 0, t || c.currentTime, 0.015) };
        gate.gain.value = this.audible(name) ? 1 : 0;
        this.buses.set(name, b);
      }
      return b;
    }

    level(name, time, value) { this.bus(name).level.gain.setValueAtTime(Math.max(0, value), time); }

    note(name, sound, pitch, vel, t0, t1, bends) {
      const b = this.bus(name);
      if (b.sound !== sound) { b.sound = sound; b.send.gain.value = ROOM[sound] ?? 0.1; }
      const make = sound === "drums" ? null : VOICES[sound] || VOICES.keys;
      const v = make ? make(this, b.input, hz(pitch), amp(vel) * (LEVEL[sound] ?? 0.25), t0, Math.max(t1, t0 + 0.01))
                     : drum(this, b.input, drumKind(name, pitch), amp(vel) * LEVEL.drums, t0);
      if (bends && v.tune) for (const [t, cents] of bends) for (const p of v.tune) p.setValueAtTime(cents, Math.max(t, t0));
      this.live.add(v);
      v.ender.onended = () => this.live.delete(v);
    }

    /// Everything stops, quickly but without a click.
    silence(now) {
      for (const v of this.live) {
        try {
          v.gain.cancelScheduledValues(now);
          v.gain.setTargetAtTime(0, now, 0.015);
          for (const s of v.sources) s.stop(now + 0.12);
        } catch { /* already stopped */ }
      }
      this.live.clear();
    }
  }

  function noiseBuffer(ctx) {
    const buffer = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
    return buffer;
  }
  function roomImpulse(ctx, seconds) {
    const n = Math.floor(ctx.sampleRate * seconds);
    const buffer = ctx.createBuffer(2, n, ctx.sampleRate);
    for (let ch = 0; ch < 2; ch++) {
      const d = buffer.getChannelData(ch);
      for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 3.2) * 0.6;
    }
    return buffer;
  }

  /// An envelope: attack to `peak`, fall toward `peak * sustain` (time constant `decay`),
  /// and from the note's end toward silence (time constant `release`). When it is quiet.
  function envelope(param, t0, t1, peak, attack, decay, sustain, release) {
    const a = Math.min(attack, Math.max(0.002, (t1 - t0) * 0.5));
    const off = Math.max(t1, t0 + a);
    param.setValueAtTime(0, t0);
    param.linearRampToValueAtTime(peak, t0 + a);
    param.setTargetAtTime(peak * sustain, t0 + a, decay);
    param.setTargetAtTime(0, off, release);
    return off + release * 6;
  }

  function osc(c, type, f, t0, detune = 0) {
    const o = c.createOscillator();
    o.type = type; o.frequency.value = f; o.detune.value = detune;
    o.start(t0);
    return o;
  }

  /// A voice from oscillators into a filter (optional) and an envelope.
  function voice(v, out, t0, t1, peak, env, oscs, filter) {
    const c = v.ctx;
    const gain = c.createGain();
    const end = envelope(gain.gain, t0, t1, peak, ...env);
    if (filter) { for (const o of oscs) o.connect(filter); filter.connect(gain); } else for (const o of oscs) o.connect(gain);
    gain.connect(out);
    for (const o of oscs) o.stop(end);
    return { node: gain, gain: gain.gain, sources: oscs, tune: oscs.map((o) => o.detune), ender: oscs[0] };
  }

  function lowpass(c, f, q = 0.7) { const l = c.createBiquadFilter(); l.type = "lowpass"; l.frequency.value = f; l.Q.value = q; return l; }

  const VOICES = {
    /// An electric piano: a sine tine, struck by a decaying FM bite.
    keys(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const carrier = osc(c, "sine", f, t0), mod = osc(c, "sine", f, t0);
      const depth = c.createGain();
      depth.gain.setValueAtTime(f * (0.6 + peak * 4), t0);
      depth.gain.setTargetAtTime(f * 0.08, t0, 0.18);
      mod.connect(depth).connect(carrier.frequency);
      const made = voice(v, out, t0, t1, peak, [0.004, 1.4, 0, 0.12], [carrier]);
      mod.stop(t1 + 1); made.sources.push(mod); made.tune.push(mod.detune);
      return made;
    },
    pad(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const oscs = [osc(c, "sawtooth", f, t0, -8), osc(c, "sawtooth", f, t0, 8), osc(c, "triangle", f / 2, t0)];
      return voice(v, out, t0, t1, peak, [0.25, 0.5, 0.8, 0.45], oscs, lowpass(c, 900 + peak * 3000));
    },
    strings(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const oscs = [osc(c, "sawtooth", f, t0, -6), osc(c, "sawtooth", f, t0, 5), osc(c, "sawtooth", f, t0, 13)];
      return voice(v, out, t0, t1, peak, [0.18, 0.4, 0.85, 0.35], oscs, lowpass(c, 2200, 0.5));
    },
    pluck(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const l = lowpass(c, 4000, 2);
      l.frequency.setValueAtTime(800 + peak * 9000, t0);
      l.frequency.setTargetAtTime(500, t0, 0.08);
      return voice(v, out, t0, t1, peak, [0.002, 0.35, 0, 0.08], [osc(c, "sawtooth", f, t0), osc(c, "square", f, t0, 7)], l);
    },
    organ(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const o = c.createOscillator();
      o.setPeriodicWave(c.createPeriodicWave(new Float32Array([0, 1, 0.7, 0.45, 0.3, 0, 0.25, 0, 0.18]), new Float32Array(9)));
      o.frequency.value = f; o.start(t0);
      return voice(v, out, t0, t1, peak, [0.01, 0.1, 1, 0.04], [o]);
    },
    bell(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const a = osc(c, "sine", f, t0), b = osc(c, "sine", f * 4, t0);
      const shimmer = c.createGain();
      shimmer.gain.setValueAtTime(0.35, t0); shimmer.gain.setTargetAtTime(0, t0, 0.12);
      const made = voice(v, out, t0, t1, peak, [0.002, 1.2, 0, 0.5], [a]);
      b.connect(shimmer).connect(made.node);   // the struck overtone, through the same envelope
      b.stop(t0 + 1.5); made.sources.push(b); made.tune.push(b.detune);
      return made;
    },
    brass(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const l = lowpass(c, 600, 1.2);
      l.frequency.setValueAtTime(500, t0);
      l.frequency.linearRampToValueAtTime(1200 + peak * 9000, t0 + 0.06);
      l.frequency.setTargetAtTime(900 + peak * 4000, t0 + 0.06, 0.3);
      return voice(v, out, t0, t1, peak, [0.035, 0.3, 0.8, 0.08], [osc(c, "sawtooth", f, t0), osc(c, "sawtooth", f, t0, 6)], l);
    },
    lead(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const oscs = [osc(c, "sawtooth", f, t0), osc(c, "square", f, t0, -5)];
      // A little vibrato once the note has settled
      const lfo = osc(c, "sine", 5.2, t0), depth = c.createGain();
      depth.gain.setValueAtTime(0, t0); depth.gain.linearRampToValueAtTime(14, t0 + 0.45);
      lfo.connect(depth); for (const o of oscs) depth.connect(o.detune);
      const made = voice(v, out, t0, t1, peak, [0.01, 0.3, 0.75, 0.09], oscs, lowpass(c, 1800 + peak * 6000));
      lfo.stop(t1 + 1); made.sources.push(lfo);
      return made;
    },
    bass(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      const l = lowpass(c, 400, 1);
      l.frequency.setValueAtTime(300 + peak * 2500, t0);
      l.frequency.setTargetAtTime(250 + peak * 600, t0, 0.12);
      return voice(v, out, t0, t1, peak, [0.004, 0.6, 0.55, 0.05], [osc(c, "sawtooth", f, t0), osc(c, "triangle", f, t0)], l);
    },
    sub(v, out, f, peak, t0, t1) {
      const c = v.ctx;
      return voice(v, out, t0, t1, peak, [0.006, 0.8, 0.85, 0.05], [osc(c, "sine", f, t0), osc(c, "triangle", f, t0)], lowpass(c, 300));
    },
  };

  // ---------------------------------------------------------------- drums

  function noiseHit(v, out, t, level, type, freq, q, decay) {
    const c = v.ctx;
    const src = c.createBufferSource();
    src.buffer = v.noise;
    src.playbackRate.value = 0.9 + Math.random() * 0.2;
    const f = c.createBiquadFilter(); f.type = type; f.frequency.value = freq; f.Q.value = q;
    const g = c.createGain();
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(level, t + 0.002);
    g.gain.setTargetAtTime(0, t + 0.002, decay);
    src.connect(f).connect(g).connect(out);
    src.start(t, Math.random() * 0.5);
    src.stop(t + decay * 7 + 0.05);
    return { gain: g.gain, sources: [src], ender: src };
  }

  function toneHit(v, out, t, level, type, from, to, sweep, decay) {
    const c = v.ctx;
    const o = c.createOscillator(); o.type = type;
    o.frequency.setValueAtTime(from, t);
    o.frequency.exponentialRampToValueAtTime(to, t + sweep);
    const g = c.createGain();
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(level, t + 0.002);
    g.gain.setTargetAtTime(0, t + 0.002, decay);
    o.connect(g).connect(out);
    o.start(t); o.stop(t + decay * 7 + 0.05);
    return { gain: g.gain, sources: [o], ender: o };
  }

  function both(a, b) { return { gain: a.gain, sources: [...a.sources, ...b.sources], ender: a.ender }; }

  function drum(v, out, kind, level, t) {
    switch (kind) {
      case "kick": return both(toneHit(v, out, t, level * 1.1, "sine", 160, 42, 0.11, 0.12), noiseHit(v, out, t, level * 0.15, "highpass", 3000, 0.7, 0.006));
      case "snare": return both(noiseHit(v, out, t, level * 0.55, "bandpass", 1900, 0.8, 0.055), toneHit(v, out, t, level * 0.35, "triangle", 210, 165, 0.05, 0.04));
      case "brush": return noiseHit(v, out, t, level * 0.35, "bandpass", 2600, 0.6, 0.07);
      case "clap": {
        let hit = noiseHit(v, out, t, level * 0.4, "bandpass", 1300, 1.2, 0.008);
        for (const d of [0.011, 0.022]) hit = both(hit, noiseHit(v, out, t + d, level * 0.4, "bandpass", 1300, 1.2, 0.008));
        return both(hit, noiseHit(v, out, t + 0.03, level * 0.45, "bandpass", 1200, 0.9, 0.06));
      }
      case "rim": return both(toneHit(v, out, t, level * 0.3, "square", 1750, 1700, 0.01, 0.012), noiseHit(v, out, t, level * 0.3, "highpass", 2500, 0.7, 0.008));
      case "hat": return noiseHit(v, out, t, level * 0.28, "highpass", 7500, 0.8, 0.018);
      case "pedal": return noiseHit(v, out, t, level * 0.2, "highpass", 6500, 0.8, 0.014);
      case "openhat": return noiseHit(v, out, t, level * 0.24, "highpass", 7000, 0.8, 0.12);
      case "ride": return both(noiseHit(v, out, t, level * 0.16, "bandpass", 6500, 0.5, 0.25), toneHit(v, out, t, level * 0.05, "square", 590, 585, 0.05, 0.2));
      case "ridebell": return both(toneHit(v, out, t, level * 0.12, "square", 760, 758, 0.05, 0.3), noiseHit(v, out, t, level * 0.08, "bandpass", 5000, 1, 0.1));
      case "crash": return noiseHit(v, out, t, level * 0.3, "highpass", 3800, 0.5, 0.45);
      case "tom1": return toneHit(v, out, t, level * 0.8, "sine", 120, 82, 0.15, 0.12);
      case "tom2": return toneHit(v, out, t, level * 0.8, "sine", 170, 118, 0.15, 0.1);
      case "tom3": return toneHit(v, out, t, level * 0.8, "sine", 230, 160, 0.15, 0.09);
      case "cowbell": return both(toneHit(v, out, t, level * 0.15, "square", 560, 560, 0.01, 0.07), toneHit(v, out, t, level * 0.12, "square", 845, 845, 0.01, 0.07));
      case "tamb": return noiseHit(v, out, t, level * 0.2, "bandpass", 9000, 1.5, 0.04);
      default: return noiseHit(v, out, t, level * 0.2, "bandpass", 8000, 1, 0.025);
    }
  }

  return { TimeMap, Player, Voices, SOUNDS, defaultSound, drumKind, prepare };
});
