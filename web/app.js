"use strict";
{
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  n.append(...kids.filter((k) => k != null && k !== false));
  return n;
};
const num = (n) => Number(n).toLocaleString("en-US");
const plural = (n, one, many = one + "s") => `${num(n)} ${n === 1 ? one : many}`;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const STIM = { tx: "auto", inputs: "auto", period: 8, host_mode: "fed", ticks: 2000, align: true };
const STARTER = `.program mine
.side_set 1

; Paste over this with your own .pio file.
.wrap_target
    out x, 1    side 0 [2]
    jmp !x low  side 1 [1]
    nop         side 1 [2]
low:
    nop         side 0 [1]
.wrap
`;

let examples = [];
// What is loaded: the program, how it is set up, and where it came from.
let cur = { text: "", name: null, host: {}, given: {}, base: {}, stim: { ...STIM }, fault: null, about: null, example: "" };
let res = null, stale = false;

// --- Python worker -------------------------------------------------------------------
let ready = false, broken = null, job = 0, waiting = null, busy = false;
const worker = new Worker("worker.js");
worker.onerror = (e) => { e.preventDefault(); engineState("failed", e.message || "the worker did not start"); };
worker.onmessage = ({ data }) => {
  if (data.stage) return engineState(data.stage, data.error);
  busy = false;
  if (data.id === job) data.ok ? show(data.result) : fail(data.error);
  if (waiting) { const next = waiting; waiting = null; send(next); }
};
function engineState(stage, error) {
  if (stage === "ready") ready = true;
  if (stage === "failed") broken = error;
  $("engine").textContent = broken ? "Python could not load here, so only the built-in examples play. " + broken
    : ready ? "" : stage + ". The first race of your own takes a few seconds.";
  if (broken && !res) fail("Python could not load.");
}
function send(message) { busy = true; worker.postMessage(message); }
function run() {
  stale = false;
  if (broken) return fail("Python could not load here, so this change cannot be raced.");
  const { text, name, given, host, stim, fault } = cur;
  const message = { id: ++job, request: { text, name, settings: given, host, ...stim, fault } };
  $("headline").textContent = ready ? "Working" : "Waiting for Python to load";
  $("detail").textContent = "";
  busy ? (waiting = message) : send(message);
}

// --- playback -----------------------------------------------------------------------
let pos = 0, playing = false, zoom = 120, start = 0, follow = true, last = 0, badAt = new Map(), badTicks = [];
const T = () => res && res.trace;
const total = () => (T() ? T().ticks : 0);
function setPlaying(on) {
  if (on && pos >= total()) { pos = 0; follow = true; }
  if (on) follow = true;
  playing = on && total() > 0;
  $("go").textContent = playing ? "Pause" : "Play";
  if (playing) { last = performance.now(); requestAnimationFrame(frame); }
}
function frame(now) {
  if (!playing) return;
  const before = pos, speed = +$("speed").value;
  pos = Math.min(total(), pos + (Math.min(100, now - last) / 1000) * speed);
  last = now;
  const hit = badTicks[0];
  if ($("stop").checked && hit != null && before <= hit && pos > hit) { pos = hit + 1; setPlaying(false); }
  if (pos >= total()) setPlaying(false);
  draw();
  if (playing) requestAnimationFrame(frame);
}
function seek(to, keep) {
  pos = Math.max(0, Math.min(total(), to));
  if (!keep) follow = true;
  draw();
}
const shown = () => Math.floor(pos + 1e-6);
function badUpTo(n) { let lo = 0, hi = badTicks.length; while (lo < hi) { const m = (lo + hi) >> 1; badTicks[m] < n ? (lo = m + 1) : (hi = m); } return lo; }

// --- drawing ------------------------------------------------------------------------
let css = {};
function colors() {
  const probe = el("i"); document.body.append(probe);
  for (const k of ["bg", "ink", "soft", "panel", "line", "rp", "chip", "bad", "badbg"]) {
    probe.style.color = `var(--${k})`; css[k] = getComputedStyle(probe).color;
  }
  probe.remove();
}
function fit(canvas, height) {
  const w = canvas.clientWidth, r = Math.min(3, devicePixelRatio || 1);
  if (canvas.width !== Math.round(w * r) || canvas.height !== Math.round(height * r)) {
    canvas.width = Math.round(w * r); canvas.height = Math.round(height * r); canvas.style.height = height + "px";
  }
  const g = canvas.getContext("2d");
  g.setTransform(r, 0, 0, r, 0, 0); g.clearRect(0, 0, w, height);
  return [g, w];
}
function lane(g, s, x0, px, from, to, y, h, color) {
  g.strokeStyle = color; g.lineWidth = 2; g.beginPath();
  let prev = null;
  for (let i = from; i < to; i++) {
    const c = s[i], yy = c === "1" ? y : c === "0" ? y + h : y + h / 2, x = x0 + (i - start) * px;
    if (prev === null) g.moveTo(x, yy); else if (prev !== yy) g.lineTo(x, yy);
    if (s[i + 1] !== c || i + 1 >= to) g.lineTo(x + px, yy);
    prev = yy;
  }
  g.stroke();
}
function hatch(g, x, y, w, h) {
  g.save(); g.beginPath(); g.rect(x, y, w, h); g.clip();
  g.strokeStyle = css.soft; g.lineWidth = 1; g.beginPath();
  for (let i = Math.floor((x - h) / 5) * 5; i < x + w; i += 5) { g.moveTo(i, y + h); g.lineTo(i + h, y); }
  g.stroke(); g.restore();
}
function rows(t) {
  const out = [];
  let y = 26;
  for (const p of t.in_pins) { out.push({ kind: "in", pin: p, y, h: 18 }); y += 34; }
  for (const p of t.pins) { out.push({ kind: "out", pin: p, y, h: 20 }); y += t.b ? 74 : 40; }
  if (t.rx_a.length || t.rx_b.length) { out.push({ kind: "rx", y, h: 20 }); y += t.b ? 62 : 34; }
  return [out, y + 4];
}
function draw() {
  const t = T(), n = shown();
  if (!css.bg) colors();
  if (!t) { const [g] = fit($("wave"), 150); g.clearRect(0, 0, 9, 9); drawMarks(); score(); return; }
  const [list, height] = rows(t), [g, W] = fit($("wave"), height);
  const small = W < 560, G = small ? 96 : 150, px = (W - G) / zoom;
  if (follow) start = Math.max(0, Math.min(pos - zoom * 0.8, Math.max(0, t.ticks - zoom)));
  start = Math.max(0, Math.min(start, Math.max(0, t.ticks - zoom * 0.5)));
  const from = Math.floor(start), to = Math.min(t.ticks, n, Math.ceil(start + zoom));
  const X = (i) => G + (i - start) * px;
  g.font = "13px Archivo, system-ui, sans-serif"; g.textBaseline = "middle";
  // time ruler
  const stepT = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000].find((s) => s * px > 62) || 5000;
  g.lineWidth = 1;
  for (let i = Math.ceil(start / stepT) * stepT; i <= Math.min(t.ticks, start + zoom); i += stepT) {
    g.strokeStyle = css.line; g.beginPath(); g.moveTo(X(i) + 0.5, 20); g.lineTo(X(i) + 0.5, height); g.stroke();
    if (X(i) < W - 24) { g.fillStyle = css.soft; g.fillText(num(i), X(i) + 3, 11); }
  }
  g.save(); g.beginPath(); g.rect(G, 0, W - G, height); g.clip();
  // mismatches behind the traces
  for (let k = badUpTo(from); k < badTicks.length && badTicks[k] < to; k++) {
    const i = badTicks[k], why = badAt.get(i), w = Math.max(px, 1.5);
    for (const r of list) {
      const hit = r.kind === "out" ? why.includes("GPIO " + r.pin.gpio) : r.kind === "rx" && why.includes("RX word");
      if (hit) { g.fillStyle = css.badbg; g.fillRect(X(i), r.y - 6, w, r.kind === "rx" ? 58 : 66); g.fillStyle = css.bad; g.fillRect(X(i), r.y - 6, w, 4); }
    }
    if (why.includes("IRQ flag")) { g.fillStyle = css.bad; g.fillRect(X(i), 20, w, 4); }
  }
  for (let i = from; i < to; i++) {
    const a = t.wait_a[i] === "1", b = t.wait_b[i] === "1";
    if (a || b) for (const r of list) if (r.kind === "out") {
      if (a) hatch(g, X(i), r.y - 2, px, r.h + 4);
      if (b && t.b) hatch(g, X(i), r.y + 32, px, r.h + 4);
    }
  }
  for (const r of list) {
    if (r.kind === "in") lane(g, t.inputs[r.pin.gpio], G, px, from, to, r.y, r.h, css.soft);
    if (r.kind === "out") {
      lane(g, t.a[r.pin.gpio], G, px, from, to, r.y, r.h, css.rp);
      if (t.b) lane(g, t.b[r.pin.gpio], G, px, from, to, r.y + 34, r.h, css.chip);
    }
    if (r.kind === "rx") [[t.rx_a, css.rp, 0], [t.rx_b, css.chip, 28]].forEach(([words, color, dy]) => {
      let clear = -1e9;
      for (const [i, word] of words) {
        if (i < from - 200 || i >= to) continue;
        g.fillStyle = color; g.fillRect(X(i), r.y + dy, 2, r.h);
        const s = "0x" + word.toString(16).toUpperCase();
        if (X(i) > clear) { g.fillText(s, X(i) + 6, r.y + dy + r.h / 2); clear = X(i) + g.measureText(s).width + 12; }
      }
    });
  }
  g.strokeStyle = css.soft; g.lineWidth = 1.5; g.beginPath(); g.moveTo(X(pos), 20); g.lineTo(X(pos), height); g.stroke();
  g.restore();
  // labels
  const label = (a, b, y, color) => {
    g.fillStyle = color; g.font = "600 13px Archivo, system-ui, sans-serif"; g.fillText(a, 10, y);
    if (b && !small) { g.fillStyle = css.soft; g.font = "13px Archivo, system-ui, sans-serif"; g.textAlign = "right"; g.fillText(b, G - 8, y); g.textAlign = "left"; }
  };
  for (const r of list) {
    if (r.kind === "in") label(small ? "In " + r.pin.gpio : "Input", small ? "" : "GPIO " + r.pin.gpio, r.y + r.h / 2, css.soft);
    if (r.kind === "out") {
      label(small ? "RP2040 · " + r.pin.gpio : "RP2040", "GPIO " + r.pin.gpio, r.y + r.h / 2, css.rp);
      if (t.b) label("Dioscuri", r.pin.chip, r.y + 34 + r.h / 2, css.chip);
      if (r.y > 40) { g.fillStyle = css.line; g.fillRect(0, r.y - 11, W, 1); }
    }
    if (r.kind === "rx") {
      label("RP2040", "RX", r.y + r.h / 2, css.rp); if (t.b) label("Dioscuri", "RX", r.y + 28 + r.h / 2, css.chip);
      g.fillStyle = css.line; g.fillRect(0, r.y - 9, W, 1);
    }
  }
  drawMarks(); score(); highlight();
}
function drawMarks() {
  const [g, W] = fit($("marks"), 10), n = total();
  if (!n) return;
  g.fillStyle = css.bad;
  let end = -1;
  for (const i of badTicks) { if (i >= pos) break; const x = Math.floor((W * i) / n); if (x > end) { g.fillRect(x, 0, 2, 10); end = x + 1; } }
}
function score() {
  const t = T(), n = shown(), bad = badUpTo(n);
  $("tick").textContent = num(n);
  $("tick-label").textContent = t ? `of ${num(t.ticks)} ticks` : "ticks";
  $("seek").max = Math.max(1, total()); $("seek").value = n;
  if (!t || !t.b) { $("bad-box").hidden = true; return; }
  $("bad-box").hidden = false;
  $("bad").textContent = num(bad);
  $("bad-label").textContent = bad === 1 ? "mismatched tick" : "mismatched ticks";
  $("bad-box").classList.toggle("on", bad > 0);
  const done = n >= t.ticks;
  let head, detail;
  if (bad) {
    const i = badTicks[0];
    head = `First mismatch at tick ${num(i)}`;
    detail = `${badAt.get(i).join(", ")} differ${badAt.get(i).length === 1 ? "s" : ""}. ` + (done ? `${num(bad)} of ${num(t.ticks)} ticks do not match.` : "");
  } else {
    head = done ? "Same on every tick" : n ? "Matching so far" : "Ready";
    detail = summary(t, done);
  }
  if ($("headline").textContent !== head) $("headline").textContent = head;
  $("detail").textContent = detail;
  $("first").hidden = !badTicks.length || (!bad && !done && n === 0) || bad === 0;
}
function summary(t, done) {
  const parts = [];
  if (done && !res.runs) parts.push("But the converter does not vouch for this program. See below.");
  else if (done) parts.push(`Both chips went through ${t.reached[0]} of the program’s ${plural(t.reached[1], "instruction")}.`);
  const waits = Object.entries(t.stalls).sort((a, b) => b[1] - a[1])[0];
  if (waits && waits[1] > t.ticks * 0.6) parts.push({
    wait_irq: "It spends most of the run waiting for an IRQ that something else must raise.",
    irq_ack: "It spends most of the run waiting for the host to clear an IRQ.",
    gpio: "It spends most of the run waiting for an input. Try another input pattern below.",
  }[waits[0]] || "");
  else if (t.pins.length && !t.edges) parts.push("No output changed. Try other TX words or a longer race.");
  if (!t.pins.length && !t.rx_a.length) parts.push("It has no output pins, and nothing reached the RX FIFO in this run.");
  if (t.stop) parts.push(t.stop);
  return parts.join(" ");
}

// --- line by line -------------------------------------------------------------------
let cellsA = {}, cellsB = [], litA = null, litB = null;
function buildLines() {
  const box = $("lines"); box.replaceChildren();
  cellsA = {}; cellsB = []; litA = litB = null;
  if (!res) return;
  const src = cur.text.split("\n"), clean = (n) => {
    const s = (src[n - 1] || "").replace(/\s*(;|\/\/).*$/, "").trim().replace(/\s+/g, " ");
    return s.startsWith(".program") ? "(start-up jump)" : s;
  };
  const asm = (res.asm || "").split("\n").filter((l) => / ; source line \d+$/.test(l)).map((l) => l.replace(/ ; source line \d+$/, "").trim().replace(/\s+/g, " "));
  const body = el("tbody"), seen = new Set();
  const add = (line, k) => {
    const fresh = !seen.has(line); seen.add(line);
    const b = el("td", { textContent: k == null ? "" : asm[k] ?? "" });
    const a = el("td", { textContent: fresh ? clean(line) : "" });
    if (fresh) cellsA[line] = a;
    if (k != null) cellsB[k] = b;
    const button = k != null && res.raced && el("button", { type: "button", textContent: "+1 tick", title: "Make Dioscuri hold this instruction one tick too long" });
    if (button) button.onclick = () => { cur.fault = k; run(); };
    const tr = el("tr", {}, el("td", { className: "n", textContent: fresh ? line : "" }), a, b, el("td", {}, button || ""));
    if (cur.fault === k && k != null) tr.className = "broken";
    body.append(tr);
  };
  if (res.chip_lines && res.words) {
    res.chip_lines.forEach((line, k) => add(line, k));
    res.source_lines.forEach((line) => { if (!seen.has(line)) add(line, null); });
  } else res.source_lines.forEach((line) => add(line, null));
  box.append(el("table", {}, body));
  $("lines-hint").hidden = !res.raced;
  const f = T() && T().fault;
  $("fault").hidden = f == null;
  if (f != null) $("fault-text").textContent = `You broke Dioscuri’s instruction ${f + 1}: it now takes one tick ${T().fault_ticks > 0 ? "longer" : "less"} than it should.`;
}
function highlight() {
  const t = T(); if (!t) return;
  const i = Math.max(0, shown() - 1), a = cellsA[res.source_lines[t.at_a[i]]], b = cellsB[t.at_b[i]];
  if (a !== litA) { litA && litA.classList.remove("at-a"); a && a.classList.add("at-a"); litA = a; }
  if (b !== litB) { litB && litB.classList.remove("at-b"); b && b.classList.add("at-b"); litB = b; }
}

// --- settings ------------------------------------------------------------------------
const FIELDS = [
  ["out_base", "First OUT pin"], ["out_count", "OUT pin count"], ["set_base", "First SET pin"], ["set_count", "SET pin count"],
  ["side_base", "First side-set pin"], ["in_base", "First input pin"], ["jmp_pin", "JMP pin"],
  ["out_right", "OUT shift", { true: "Right (LSB first)", false: "Left (MSB first)" }], ["autopull", "Autopull", { true: "On", false: "Off" }], ["pull_threshold", "Autopull at bits"],
  ["in_right", "IN shift", { true: "Right", false: "Left" }], ["autopush", "Autopush", { true: "On", false: "Off" }], ["push_threshold", "Autopush at bits"],
  ["fifo_join", "FIFO join", { none: "None", tx: "TX, 8 deep", rx: "RX, 8 deep" }], ["entry", "Start at instruction"],
  ["initial_pins", "Pins high at start (mask)"], ["initial_dirs", "Pins that are outputs (mask)"],
  ["initial_x", "X at start"], ["initial_y", "Y at start"], ["initial_isr", "ISR at start"], ["initial_osr", "OSR at start"],
  ["sm_hz", "State machine rate, Hz"],
];
function buildSettings() {
  const box = $("settings"); box.replaceChildren();
  if (!res) return;
  for (const [key, title, options] of FIELDS) {
    const value = key in cur.given ? cur.given[key] : res.settings[key], mine = key in cur.given, why = res.assumed[key];
    let input;
    if (options) {
      input = el("select", { id: "f-" + key }, ...Object.entries(options).map(([v, name]) => el("option", { value: v, textContent: name })));
      input.value = String(value ?? "");
    } else input = el("input", { id: "f-" + key, inputMode: "numeric", autocomplete: "off", value: value == null ? "" : /mask/.test(title) ? "0x" + value.toString(16) : value });
    const note = el("small", { textContent: !mine && why ? "Assumed: " + why : value == null ? "Not set" : "" });
    input.onchange = () => {
      const raw = input.value.trim();
      if (raw === "") delete cur.given[key];
      else if (options) cur.given[key] = raw === "true" ? true : raw === "false" ? false : raw;
      else {
        const v = Number(raw);
        if (!Number.isInteger(v) || v < 0) { note.textContent = "Needs a whole number, like 5 or 0x1C"; note.className = "badtext"; return; }
        cur.given[key] = v;
        if (key === "sm_hz" && !("tolerance_ppm" in cur.given)) cur.given.tolerance_ppm = 20000;
      }
      run();
    };
    box.append(el("label", { className: mine ? "yours" : why ? "assumed" : "" }, title, input, note));
  }
  $("reset-settings").hidden = JSON.stringify(cur.given) === JSON.stringify(cur.base);
  const n = Object.keys(res.assumed).length;
  $("settings-count").textContent = n ? `${n} assumed` : "";
}
function fillStim() {
  const s = cur.stim, t = T();
  $("tx").value = s.tx; $("inputs").value = s.inputs; $("period").value = s.period; $("host-mode").value = s.host_mode; $("align").checked = s.align;
  if (![...$("ticks").options].some((o) => +o.value === s.ticks)) $("ticks").append(el("option", { value: s.ticks, textContent: num(s.ticks) + " ticks" }));
  $("ticks").value = s.ticks;
  $("tx").disabled = !!t && !t.uses_tx; $("inputs").disabled = $("period").disabled = !!t && !t.uses_in;
  $("inputs-hint").textContent = !t ? "" : !t.uses_in ? "This program reads no pins" : s.inputs === "auto" ? "Picked: " + { serial: "serial bytes", square: "square waves", random: "random", low: "held low", high: "held high" }[t.input_kind] : "";
}
function buildVerdict() {
  const line = $("verdict-line"), list = $("reasons"); list.replaceChildren();
  if (!res) { line.textContent = ""; return; }
  const assumed = Object.keys(res.assumed).length || res.converter_assumptions.length;
  line.textContent = {
    unchanged: "Runs. Every instruction maps one to one, with the same timing",
    converted: `Runs. Rewritten for Dioscuri with the same timing: ${plural(res.size[0], "instruction")} became ${res.size[1]}`,
    needs_edits: "Needs edits. The converter cannot promise the same behavior",
    cannot_run: "Cannot run. The program needs something Dioscuri does not have",
  }[res.verdict] + (res.runs && assumed ? ", with the settings shown above." : ".");
  const item = (text, src) => list.append(el("li", { textContent: text + (src ? ` (line ${src})` : "") }));
  res.notes.forEach((n) => item(n));
  const order = ["cannot_run", "needs_edits", "converted"];
  const merged = new Map();
  for (const r of [...res.reasons].sort((a, b) => order.indexOf(a.severity) - order.indexOf(b.severity))) {
    if (!merged.has(r.message)) merged.set(r.message, []); merged.get(r.message).push(r.line);
  }
  for (const [message, lines] of merged) item(message + ".", lines.length > 3 ? lines.slice(0, 3).join(", ") + " and more" : lines.join(", "));
  res.conditions.forEach((c) => item("On condition: " + c.message.replace(/\.$/, "") + ".", c.line));
  if (res.rate) item(`Clock: asks for ${num(Math.round(res.rate.requested_hz))} Hz. Dioscuri divides 50 MHz by ${res.rate.divider} and gets ${num(Math.round(res.rate.actual_hz))} Hz, ${(res.rate.error_ppm / 1e4).toFixed(2)}% off. One tick is ${num(res.rate.divider * 20)} ns.`);
  else item("Clock: no rate is given, so only tick counts are compared. Dioscuri divides 50 MHz by a whole number, and can miss some rates.");
}

// --- showing a result -----------------------------------------------------------------
function show(result, hold) {
  res = result; stale = false;
  cur.name = res.name;
  const t = T();
  badTicks = t ? t.mismatches.map((m) => m[0]) : []; badAt = new Map(t ? t.mismatches : []);
  zoom = t && t.ticks < zoom ? t.ticks : zoom;
  $("program-label").hidden = res.programs.length < 2;
  $("program").replaceChildren(...res.programs.map((n) => el("option", { value: n, textContent: n })));
  $("program").value = res.name;
  $("submit").disabled = false;
  for (const id of ["go", "restart", "back", "step", "in", "out", "seek"]) $(id).disabled = !t;
  buildLines(); buildSettings(); fillStim(); buildVerdict(); about();
  pos = 0; follow = true; setPlaying(false);
  if (!t || !t.b) {
    $("headline").textContent = res.verdict === "cannot_run" ? "Dioscuri cannot run this one" : "Dioscuri cannot race this one yet";
    const why = res.reasons.find((r) => r.severity === res.verdict);
    $("detail").textContent = (why ? why.message + ". " : "") + (t ? "Showing the RP2040 alone." : "");
    $("first").hidden = true;
  }
  if (t && !hold && !calm.matches) setPlaying(true); else { if (calm.matches) pos = total(); draw(); }
}
function fail(message) {
  setPlaying(false); res = null; badTicks = []; badAt = new Map(); pos = 0;
  $("headline").textContent = "Could not read this program"; $("detail").textContent = message;
  $("first").hidden = true; $("submit").disabled = true;
  buildLines(); buildSettings(); buildVerdict(); draw();
}
function about() {
  const p = $("about"); p.replaceChildren();
  const a = cur.about; if (!a) return;
  p.append(el("b", { textContent: a.title }), a.by ? " by " + a.by : "", a.note ? ". " + a.note : "");
  if (a.license) p.append(" License: " + a.license + ".");
  if (/^https:\/\//.test(a.link || "")) p.append(" ", el("a", { href: a.link, textContent: "Original", rel: "noopener noreferrer nofollow", target: "_blank" }));
}
function load(next, result) {
  cur = { text: "", name: null, host: {}, given: {}, fault: null, about: null, example: "", ...next, stim: { ...STIM, ...next.stim } };
  cur.base = next.base || structuredClone(cur.given);
  $("source").value = cur.text; $("example").value = cur.example;
  hostFiles(); fillStim(); about();
  view("race");
  result ? (job++, waiting = null, show(result)) : run();
}
function loadExample(id) {
  const e = examples.find((x) => x.id === id); if (!e) return;
  load({ text: e.text, name: e.program, given: structuredClone(e.settings), stim: e.stim, example: id, about: { title: e.title, note: e.note } }, e.result);
}
function hostFiles() {
  $("host-files").replaceChildren(...Object.keys(cur.host).map((name) => {
    const b = el("button", { type: "button", textContent: `Remove ${name}` });
    b.onclick = () => { delete cur.host[name]; hostFiles(); run(); };
    return el("div", { className: "row" }, el("span", { textContent: `Also reading setup code from ${name}` }), b);
  }));
}

// --- gallery ---------------------------------------------------------------------------
// One interface, three stores. Shared: the claude.ai page's database, one document per
// person, so nobody can change anyone else's entries. GitHub: approved issues, published
// with the page as gallery.json. Local: this browser only.
const LIMIT = { source: 60000, person: 200000 };
let store = null, entries = [], opened = "";
const text = (v, n) => (typeof v === "string" ? v.slice(0, n) : "");
function tidy(id, owner, e) { // entries are written by other people: keep only what has the right shape
  if (!e || typeof e !== "object" || !/^[a-z0-9]{6,20}$/.test(id) || !text(e.source, 1)) return null;
  const s = e.stim && typeof e.stim === "object" ? e.stim : {}, r = e.result && typeof e.result === "object" ? e.result : {};
  const host = Object.fromEntries(Object.entries(e.host && typeof e.host === "object" ? e.host : {}).filter(([, v]) => typeof v === "string").slice(0, 12));
  return {
    id, owner, title: text(e.title, 80) || "Untitled", by: text(e.by, 110), note: text(e.about, 400), link: text(e.link, 300), license: text(e.license, 60),
    source: text(e.source, LIMIT.source), program: text(e.program, 80), host, given: e.given && typeof e.given === "object" ? e.given : {}, at: +e.at || 0,
    stim: { tx: text(s.tx, 4000) || "auto", inputs: text(s.inputs, 12) || "auto", period: +s.period || 8, host_mode: s.host_mode === "slow" ? "slow" : "fed", ticks: +s.ticks || 2000, align: s.align !== false },
    result: { verdict: text(r.verdict, 12), bad: Number.isInteger(r.bad) ? r.bad : null, ticks: +r.ticks || 0, thumb: (Array.isArray(r.thumb) ? r.thumb : []).slice(0, 2).map((p) => (Array.isArray(p) ? p : []).slice(0, 2).map((x) => text(x, 160))) },
  };
}
const collect = (docs) => docs.flatMap(([owner, items]) => Object.entries(items || {}).map(([id, e]) => tidy(id, owner, e))).filter(Boolean).sort((a, b) => b.at - a.at);

function localStore() {
  const KEY = "pio-gallery", read = () => { try { return JSON.parse(localStorage.getItem(KEY)) || {}; } catch { return {}; } };
  const write = (v) => { localStorage.setItem(KEY, JSON.stringify(v)); got(collect([["me", v]])); };
  return {
    shared: false, canWrite: true, note: "This copy of the page has no shared gallery. What you submit is kept in this browser only.",
    start: () => got(collect([["me", read()]])),
    add: async (id, e) => write({ ...read(), [id]: e }),
    remove: async (entry) => { const v = read(); delete v[entry.id]; write(v); },
    mine: () => true,
  };
}
async function sharedStore(db) {
  const user = await claude.use("user"), me = user && (await user.id()), owner = user ? await user.isOwner() : false, can = user ? await user.can("data.write") : null;
  const all = new Map();
  const save = async (id, items) => { await db.doc("gallery/" + id).set({ items }); };
  return {
    shared: true, canWrite: !!me && can !== false, note: "", start() {
      let timer = setTimeout(() => note("The gallery is not answering yet. Still trying."), 10000);
      db.collection("gallery").onSnapshot((snap) => {
        if (!snap.metadata.fromCache || snap.docs.length) { clearTimeout(timer); timer = null; }
        all.clear(); snap.docs.forEach((d) => all.set(d.id, d.data().items));
        got(collect([...all]), !snap.metadata.fromCache);
      }, () => { clearTimeout(timer); note("The gallery could not be loaded. Racing still works."); });
    },
    async add(id, e) {
      const snap = await db.doc("gallery/" + me).get();
      const items = { ...(snap.exists ? snap.data().items : {}), [id]: e };
      if (JSON.stringify(items).length > LIMIT.person) throw new Error("full");
      await save(me, items);
    },
    async remove(entry) {
      const snap = await db.doc("gallery/" + entry.owner).get(); if (!snap.exists) return;
      const items = { ...snap.data().items }; delete items[entry.id]; await save(entry.owner, items);
    },
    mine: (entry) => owner || entry.owner === me,
  };
}
// Submitting on the public page opens a GitHub issue. host/gallery.py reads it back, so the two must agree.
const INTRO = "Submitted from the Bring your own .pio page. Please leave the text below as it is.";
function issueBody(e) {
  const block = (name, kind, s) => {
    const longest = Math.max(2, ...(s.match(/`+/g) || []).map((x) => x.length)), fence = "`".repeat(longest + 1);
    return `### ${name}\n\n${fence}${kind}\n${s}\n${fence}`;
  };
  const { title, by, about, link, license, program, given: settings, stim: stimulus } = e;
  return [INTRO, block("Program", "pio", e.source), ...Object.entries(e.host).map(([n, s]) => block("File " + n, "c", s)),
    block("Details", "json", JSON.stringify({ title, by, about, link, license, program, settings, stimulus }, null, 1))].join("\n\n");
}
function githubStore({ repository, entries: list }) {
  const items = Object.entries(list).map(([id, e]) => tidy(id, "", e)).filter(Boolean).sort((a, b) => b.at - a.at);
  return {
    shared: true, canWrite: true, note: "", mine: () => false, start: () => got(items),
    submitNote: "This opens a GitHub issue with your program in it, so you need a GitHub account. The issue is public under your GitHub name. The program joins the gallery once the owner approves it.",
    async add(_, e) {
      const body = issueBody(e).replace(/\r\n/g, "\n"); if (body.length > LIMIT.source) throw new Error("large");
      const to = (b) => `https://github.com/${repository}/issues/new?` + new URLSearchParams({ title: "Gallery: " + e.title, body: b });
      const whole = to(body), fits = whole.length < 6000; // GitHub refuses much longer links
      const paste = $("handoff-text"); paste.value = body; paste.hidden = fits; $("handoff-link").href = fits ? whole : to("");
      let copied = false; if (!fits) try { await navigator.clipboard.writeText(body); copied = true; } catch {}
      $("handoff-note").textContent = fits ? "Your program is filled in. Press the green button on GitHub to send it."
        : copied ? "This program is too long to fill in for you, so it has been copied. On GitHub, paste it into the description, then press the green button."
          : "This program is too long to fill in for you. Copy the text below, paste it into the description on GitHub, then press the green button.";
      $("handoff").showModal(); if (!fits && !copied) paste.select();
      return "handoff";
    },
  };
}
function note(message) { $("gallery-note").textContent = message; $("gallery-note").hidden = !message; }
function got(list, sure = true) {
  entries = list; cards();
  const said = store && store.note;
  note([said, !list.length && sure ? "Nothing here yet. Race a program, then press “Submit to gallery”." : ""].filter(Boolean).join(" "));
  route();
}
function thumb(canvas, pairs) {
  const [g, W] = fit(canvas, 76); const keep = start; start = 0;
  pairs.slice(0, 1).forEach(([a, b]) => {
    if (a) lane(g, a, 6, (W - 12) / Math.max(1, a.length), 0, a.length, b ? 12 : 29, 18, b ? css.rp : css.soft);
    if (b) lane(g, b, 6, (W - 12) / Math.max(1, b.length), 0, b.length, 46, 18, css.chip);
  });
  start = keep;
}
function card({ title, by, note: words, result, watch, remove }) {
  const said = result.bad == null ? "RP2040 only" : result.bad ? `${plural(result.bad, "mismatched tick")}` : `Matched on all ${num(result.ticks)} ticks`;
  const canvas = el("canvas"), w = el("button", { type: "button", className: "main", textContent: "Watch" }); w.onclick = watch;
  w.setAttribute("aria-label", "Watch " + title);
  let r = null;
  if (remove) {
    r = el("button", { type: "button", textContent: "Remove" });
    r.onclick = async () => {
      if (r.dataset.sure !== "1") { r.dataset.sure = "1"; r.textContent = "Remove for everyone?"; return; }
      r.disabled = true; try { await remove(); } catch { r.disabled = false; r.textContent = "Could not remove"; }
    };
  }
  const n = el("article", { className: "card" }, el("h3", { textContent: title }), canvas,
    el("div", { className: "meta" }, el("span", { className: result.bad ? "badtext" : "", textContent: said }), by ? " · by " + by : ""),
    words && el("p", { textContent: words }), el("div", { className: "row" }, w, r));
  n.paint = () => thumb(canvas, result.thumb);
  return n;
}
function thumbOf(r) {
  const t = r.trace; if (!t) return [];
  const flips = (s) => { let n = 0; for (let i = 1; i < Math.min(160, s.length); i++) n += s[i] !== s[i - 1]; return n; };
  const pins = t.pins.map((p) => p.gpio).sort((a, b) => flips(t.a[b]) - flips(t.a[a])).slice(0, 2);
  const first = t.mismatches.length ? Math.max(0, t.mismatches[0][0] - 60) : 0;
  if (!pins.length) return t.in_pins.slice(0, 1).map((p) => [t.inputs[p.gpio].slice(0, 160), ""]);
  return pins.map((p) => [t.a[p].slice(first, first + 160), t.b ? t.b[p].slice(first, first + 160) : ""]);
}
const resultOf = (r) => ({ verdict: r.verdict, bad: r.trace && r.trace.b ? r.trace.mismatches.length : null, ticks: r.trace ? r.trace.ticks : 0, thumb: thumbOf(r) });
function cards() {
  const q = $("search").value.trim().toLowerCase();
  const list = entries.filter((e) => !q || [e.title, e.by, e.note, e.program].join(" ").toLowerCase().includes(q));
  $("cards").replaceChildren(...list.map((e) => card({ ...e, watch: () => watch(e), remove: store.mine(e) && (() => store.remove(e)) })));
  if (q && !list.length && entries.length) $("cards").append(el("p", { textContent: "Nothing matches that search." }));
  paint();
}
function paint() { if (!$("gallery").hidden) { colors(); document.querySelectorAll(".card").forEach((c) => c.paint()); } }
function watch(e) {
  opened = "watch-" + e.id;
  load({ text: e.source, name: e.program || null, host: { ...e.host }, given: structuredClone(e.given), stim: e.stim, about: { title: e.title, by: e.by, note: e.note, license: e.license, link: e.link } });
  location.hash = opened;
}
function view(name) {
  const g = name === "gallery";
  $("race").hidden = g; $("gallery").hidden = !g;
  $("tab-race").setAttribute("aria-pressed", String(!g)); $("tab-gallery").setAttribute("aria-pressed", String(g));
  if (g) { setPlaying(false); paint(); } else draw();
}
function route() {
  const h = location.hash.slice(1);
  if (h === "gallery") { opened = ""; return view("gallery"); }
  if (h.startsWith("watch-") && h !== opened) { const e = entries.find((x) => "watch-" + x.id === h); if (e) watch(e); }
}
async function connect() {
  let db = null;
  try { if (self.claude && claude.use) db = await claude.use("db"); store = db ? await sharedStore(db) : null; } catch {}
  if (!store) try { const r = await fetch("gallery.json", { cache: "no-cache" }); if (r.ok) store = githubStore(await r.json()); } catch {}
  store = store || localStore();
  store.start();
}

// --- controls ---------------------------------------------------------------------------
$("go").onclick = () => setPlaying(!playing);
$("restart").onclick = () => { seek(0); setPlaying(true); };
$("back").onclick = () => { setPlaying(false); seek(shown() - 1); };
$("step").onclick = () => { setPlaying(false); seek(shown() + 1); };
$("seek").oninput = (e) => { setPlaying(false); seek(+e.target.value); };
const zoomBy = (f) => { const c = start + zoom / 2; zoom = Math.max(16, Math.min(Math.max(16, total()), zoom * f)); start = c - zoom / 2; draw(); };
$("in").onclick = () => zoomBy(0.5); $("out").onclick = () => zoomBy(2);
$("first").onclick = () => { setPlaying(false); seek(badTicks[0] + 1); };
let drag = null;
$("wave").onpointerdown = (e) => { drag = [e.clientX, start]; $("wave").setPointerCapture(e.pointerId); };
$("wave").onpointermove = (e) => { if (!drag || Math.abs(e.clientX - drag[0]) < 4 && follow) return; follow = false; start = drag[1] - ((e.clientX - drag[0]) * zoom) / ($("wave").clientWidth - ($("wave").clientWidth < 560 ? 96 : 150)); draw(); };
$("wave").onpointerup = $("wave").onpointercancel = () => (drag = null);
$("source").oninput = () => {
  if ($("source").value === cur.text) return;
  const gone = cur.example || cur.about;
  cur.text = $("source").value; cur.fault = null; stale = true;
  if (gone) { cur.example = ""; $("example").value = ""; cur.about = null; about(); }
  $("headline").textContent = "Edited"; $("detail").textContent = "Press “Race it” to run the new version."; $("submit").disabled = true; setPlaying(false);
};
$("source").onkeydown = (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); run(); } };
$("run").onclick = () => { cur.text = $("source").value; run(); $("race").querySelector(".scope").scrollIntoView({ block: "nearest" }); };
$("program").onchange = (e) => { cur.name = e.target.value; cur.given = {}; cur.base = {}; cur.fault = null; cur.example = ""; cur.about = null; $("example").value = ""; run(); };
$("example").onchange = (e) => { location.hash = ""; opened = ""; e.target.value && loadExample(e.target.value); };
$("paste").onclick = () => { location.hash = ""; opened = ""; load({ text: STARTER }); $("source").focus(); $("source").select(); $("source").scrollIntoView({ block: "center" }); };
$("open").onclick = () => $("files").click();
async function take(files) {
  const read = await Promise.all([...files].slice(0, 12).map(async (f) => [f.name, f.size > 400000 ? null : await f.text()]));
  const big = read.find(([, t]) => t === null); if (big) return fail(`${big[0]} is too large to read here.`);
  const pio = read.find(([n, t]) => /\.pio$/i.test(n) || /^\s*\.program\s/m.test(t)), host = Object.fromEntries(read.filter((f) => f !== pio));
  if (pio) { location.hash = ""; opened = ""; load({ text: pio[1], host, about: { title: pio[0] } }); }
  else if (read.length) { Object.assign(cur.host, host); hostFiles(); run(); }
}
$("files").onchange = (e) => { take(e.target.files); };
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", (e) => { if (e.dataTransfer.files.length) { e.preventDefault(); take(e.dataTransfer.files); } });
const stim = (id, key, get) => ($(id).onchange = () => { cur.stim[key] = get($(id)); run(); });
stim("tx", "tx", (i) => i.value.trim() || "auto"); stim("inputs", "inputs", (i) => i.value); stim("period", "period", (i) => Math.max(1, Math.min(4096, parseInt(i.value) || 8)));
stim("host-mode", "host_mode", (i) => i.value); stim("ticks", "ticks", (i) => +i.value); stim("align", "align", (i) => i.checked);
$("reset-settings").onclick = () => { cur.given = structuredClone(cur.base); run(); };
$("unfault").onclick = () => { cur.fault = null; run(); };
$("tab-race").onclick = () => { if (location.hash === "#gallery") location.hash = opened; view("race"); };
$("tab-gallery").onclick = () => { location.hash = "gallery"; view("gallery"); };
$("search").oninput = cards;
addEventListener("hashchange", route);
document.addEventListener("keydown", (e) => { if (e.key === " " && e.target === document.body && !$("race").hidden) { e.preventDefault(); setPlaying(!playing); } });

$("submit").onclick = () => {
  $("submit-error").textContent = "";
  $("submit-note").textContent = !store ? "The gallery is still connecting." : store.submitNote ? store.submitNote : store.shared
    ? "Everyone who can open this page will be able to watch it, read the code and see the settings." + (T() && T().fault != null ? " The fault you added is left out." : "")
    : store.note;
  $("s-send").disabled = !store || !store.canWrite;
  if (store && !store.canWrite) $("submit-error").textContent = "You can watch here, but the owner has not given you permission to submit.";
  if (cur.about && !$("s-title").value) $("s-title").value = cur.about.title;
  else if (!$("s-title").value) $("s-title").value = cur.name || "";
  $("dialog").showModal();
};
$("handoff-close").onclick = () => $("handoff").close();
$("s-cancel").onclick = () => $("dialog").close();
$("form").onsubmit = async (e) => {
  e.preventDefault();
  const error = (m) => ($("submit-error").textContent = m), v = (id) => $(id).value.trim();
  const link = v("s-link"); if (link && !/^https:\/\//.test(link)) return error("The link must start with https://");
  if (cur.text.length > LIMIT.source || JSON.stringify(cur.host).length > LIMIT.source) return error("This is too large for the gallery. Keep the program, and the C files, under 60,000 characters each.");
  $("s-send").disabled = true; $("s-send").textContent = "Submitting";
  try {
    const { fault, ...rest } = resultOf(res), id = [...crypto.getRandomValues(new Uint8Array(12))].map((b) => (b % 36).toString(36)).join("");
    let result = rest;
    if (T() && T().fault != null) result = { ...rest, bad: null, thumb: [] };
    const next = await store.add(id, { title: v("s-title"), by: v("s-by"), about: v("s-about"), link, license: v("s-license"), source: cur.text, program: res.name, host: cur.host, given: cur.given, stim: cur.stim, result, at: Date.now() });
    $("dialog").close(); $("form").reset(); if (next === "handoff") return;
    location.hash = "gallery"; view("gallery");
  } catch (x) {
    error(x && x.message === "large" ? "This is too large for a GitHub issue. Keep the program and its C files under 60,000 characters in total."
      : x && x.message === "full" ? "You have used all your gallery space. Remove one of your older programs first."
      : x && x.code === "invalid_argument" ? "You can watch here, but the owner has not given you permission to submit." : "It was not saved. Check your connection and try again.");
  } finally { $("s-send").disabled = false; $("s-send").textContent = "Submit"; }
};

const resized = new ResizeObserver(() => { draw(); paint(); });
resized.observe($("race")); resized.observe($("gallery"));
const themed = () => { colors(); draw(); paint(); };
new MutationObserver(themed).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", themed);
if (document.fonts) document.fonts.ready.then(themed);

async function boot(saved) {
  try {
    examples = await (await fetch("examples.json")).json();
    $("example").append(el("option", { value: "", textContent: "Your own" }), ...examples.map((e) => el("option", { value: e.id, textContent: e.title })));
    $("house").replaceChildren(...examples.map((e) => card({ title: e.title, note: e.note, result: resultOf(e.result), watch: () => { opened = ""; location.hash = ""; loadExample(e.id); } })));
  } catch { $("about").textContent = "The built-in examples could not be loaded. Pasting a program still works."; }
  if (saved && saved.text) load(saved, saved.example && !saved.changed ? (examples.find((e) => e.id === saved.example) || {}).result : null);
  else if (examples.length && !cur.text) loadExample("ws2812");
  connect(); route();
}
const hot = self.claude && claude.hot;
if (hot && hot.snapshot) hot.snapshot(() => ({ ...cur, text: $("source").value, changed: true }));
hot && hot.ready ? hot.ready(boot) : boot(hot && hot.data);
}
