"""Run one .pio program on the RP2040 model and the Dioscuri model, side by side.

This is the engine behind web/ ("Bring your own .pio"). It adds no chip
semantics of its own: the converter, the RP2040 model and the Dioscuri
reference model are the ones the converter tests use. It fills in what a pasted
file leaves out, gives both models the same inputs and host traffic, and
compares them on every state machine tick.

Both models are software. Nothing here is RTL, gate or board evidence.
"""

from collections import deque
import json
import random
import re

from . import pio_convert, pio_convert_startup as startup
from .pio_convert_frontend import decode, read_programs
from .pio_reference import Engine, RESUME, START
from .rp2040_pio_model import StateMachine

RUNS = ("unchanged", "converted")
FIFO_STALLS = ("autopull", "autopush", "pull", "push")
MAX_TICKS = 20000
MAX_SOURCE = 60000
SELECTORS = dict(X=0, Y=1, OSR=2, ISR=3, PINS=4, SHIFTCTRL=16, EXECCTRL=17, PINCTRL=18,
                 DIVIDER=19, ROUTE=22, DIRS=23, OD=24, FILTER=25)  # fmt: skip
# Values for C parameters that are choices of the application, not the program.
PARAMS = dict(n_bits=8, bits_per_word=8, bits_per_frame=32, bits=16, cpol=False, cpha=False, rgbw=False)
RP_KEYS = ("out_base out_count set_base set_count side_base in_base jmp_pin in_right out_right autopush "
           "autopull push_threshold pull_threshold fifo_join entry sm").split()  # fmt: skip


class RaceError(ValueError):
    """A message for the person who pasted the program."""


# --- settings a pasted file leaves out ------------------------------------------------


def _strip_c(text):
    """Blank the C blocks, keeping line numbers."""
    return re.sub(r"(?ms)^[ \t]*%\s*[\w-]+\s*\{.*?^[ \t]*%\}", lambda m: "\n" * m[0].count("\n"), text)


def _needs(p, code):
    """What the program's own instructions require of its pins and FIFOs."""
    ss = p.meta["sideset"]
    n = dict(out=0, set=0, side=0, read=0, waits=0, jmp=False, pads=set(), rel=False)
    pull = push = out = into = False
    for i in code:
        width = i.idx or 32
        if i.op == 3:
            out = True
            if i.sel in (0, 4):
                n["out"] = max(n["out"], width)
                if i.sel == 4:
                    n["pads"].add("out")
        elif i.op == 5:
            if i.sel == 0:
                n["out"] = n["out"] or 1
            pull |= i.sel == 7
            push |= i.arg & 7 == 6
            if i.arg & 7 == 0:
                n["read"] = max(n["read"], 32)
        elif i.op == 7 and i.sel in (0, 4):
            n["set"] = max(n["set"], i.idx.bit_length(), 1)
            if i.sel == 4:
                n["pads"].add("set")
        elif i.op == 2:
            into = True
            if i.sel == 0:
                n["read"] = max(n["read"], width)
        elif i.op == 1 and i.sel & 3 == 1:
            n["waits"] = max(n["waits"], i.idx + 1)
        elif i.op == 0 and i.sel == 6:
            n["jmp"] = True
        elif i.op == 4:
            pull |= bool(i.arg & 128)
            push |= not i.arg & 128
        if i.side is not None:
            n["side"] = ss["size"] - ss["optional"]
            if ss["pindirs"]:
                n["pads"].add("side")
    n["autopull"], n["autopush"] = out and not pull, into and not push
    return n


def _assume(p, code, report, given, c_code):
    """Fill missing fields. Returns {field: (value, reason)}; never replaces a known value."""
    known = {k: v for k, v in report.get("config", {}).items() if v is not None} | given
    n, add = _needs(p, code), {}

    def fill(key, value, why):
        if key not in known:
            add[key] = (value, why)
            known[key] = value

    for name in report.get("missing_params") or []:
        if name in PARAMS:
            add.setdefault("params", ({}, "usual value for this C parameter"))[0][name] = PARAMS[name]
    if "params" in add:  # the reader derives fields from these; look again first
        return add
    free = 2
    for group in ("out", "set", "side"):
        if not n[group]:
            continue
        key = group + "_base"
        if key in known:
            free = max(free, known[key] + n[group])
    for group in ("out", "set", "side"):
        if not n[group]:
            continue
        if group != "side":
            wide = group == "out" and n[group] > 12
            fill(group + "_count", 8 if wide else min(n[group], 5 if group == "set" else 12),
                 "shifts more bits than it is likely to have pins; set the real count" if wide
                 else "pins the program writes")  # fmt: skip
        width = n[group] if group == "side" else known[group + "_count"]
        if group + "_base" not in known:
            fill(group + "_base", free, "pin number is your choice on real hardware")
            free += width
    if n["read"] or n["waits"]:
        pads = sorted(n["pads"])
        base = known.get(pads[0] + "_base") if pads else None
        fill("in_base", free if base is None else base, "pin number is your choice on real hardware")
        free = max(free, known["in_base"] + min(max(n["read"], n["waits"]), 6))
    if n["jmp"]:
        fill("jmp_pin", known.get("in_base", free), "same pin as the input")
    for key, value in (("out_count", 1), ("set_count", 1), ("out_base", free), ("set_base", free),
                       ("side_base", free), ("in_base", free), ("jmp_pin", free)):  # fmt: skip
        if key in (report.get("missing") or []):  # set by the C code to something unreadable, and unused here
            fill(key, value, "set in C code the converter could not follow")
    explicit = re.search(r"set_(out|in)_shift|sm_config_set_fifo", c_code)
    config = report.get("config", {})
    for flag, group in (("autopull", "out"), ("autopush", "in")):
        if not p.meta[group] and not explicit and not config.get(flag) and flag not in given and n[flag]:
            add[flag] = (True, "the program never " + ("pulls" if group == "out" else "pushes") + " by itself")
        if flag in (report.get("missing") or []) and flag not in known:
            fill(flag, n[flag], "guessed from the instructions")
        fill(flag, False, "SDK default")
    fill("pull_threshold", 32, "SDK default")
    fill("push_threshold", 32, "SDK default")
    fill("in_right", True, "SDK default")
    fill("out_right", True, "SDK default")
    fill("fifo_join", "none", "SDK default")
    fill("entry", 0, "first instruction")
    fill("initial_pins", 0, "all low")
    if "initial_dirs" not in given and (not config.get("initial_dirs")):
        mask = 0
        for group in ("out", "set", "side"):
            if n[group] and group not in n["pads"] and group + "_base" in known:
                width = n[group] if group == "side" else known[group + "_count"]
                mask |= ((1 << width) - 1) << known[group + "_base"]
        for group in n["pads"]:  # shared pins stay under the program's control
            if group + "_base" in known:
                width = n[group] if group == "side" else known[group + "_count"]
                mask &= ~(((1 << width) - 1) << known[group + "_base"])
        if mask or "initial_dirs" in (report.get("missing") or []):
            add["initial_dirs"] = (mask & ((1 << 30) - 1), "the pins the program drives are outputs")
    return add


class _Deferred:
    """Record the one-shot startup instruction, which the report describes but does not encode."""

    def __enter__(self):
        self.original, self.seen = startup.execute, {}

        def execute(p, *args, **kwargs):
            result = self.original(p, *args, **kwargs)
            self.seen[p.name] = result[1]
            return result

        startup.execute = execute
        return self

    def __exit__(self, *_):
        startup.execute = self.original


def _convert(text, name, settings, host):
    with _Deferred() as deferred:
        results = pio_convert.convert(
            text, {name: settings} if settings else None, force=True, host=host or None, assign_pins=True
        )
    return next(r for r in results if r.name == name), deferred.seen.get(name)


def prepare(text, name, given=None, host=None):
    """Convert, assuming whatever is still missing. Returns (result, deferred, settings, assumed, notes)."""
    given = dict(given or {})
    if len(text) > MAX_SOURCE:
        raise RaceError(f"The file is over {MAX_SOURCE:,} characters.")
    try:
        _, programs = read_programs(text)
    except ValueError as exc:
        raise RaceError(str(exc)[0].upper() + str(exc)[1:] + ".") from exc
    p = next((q for q in programs if q.name == name), programs[0])
    name = p.name
    if p.errors:
        line, message = p.errors[0]
        if "tuple.index" in message or "not in list" in message:
            message = "this is not an instruction or operand the RP2040 has"
        raise RaceError(f"Line {line}: {message}.")
    code = [decode(w, p.meta["sideset"]) for w in p.words]
    c_code = "\n".join(str(b) for b in p.blocks) + "\n".join((host or {}).values())

    def settle(source, start, files):
        settings, assumed = dict(start), {}
        for _ in range(3):
            result, deferred = _convert(source, name, settings, files)
            more = _assume(p, code, result.report, settings, c_code)
            if not more:
                break
            for key, (value, why) in more.items():
                if key == "params":
                    value = {**value, **settings.get("params", {})}
                settings[key] = value
                assumed[key] = why
            result, deferred = _convert(source, name, settings, files)
        return result, deferred, settings, assumed

    outcome = settle(text, given, host)
    notes = []
    bare = _strip_c(text)
    if outcome[0].verdict not in RUNS and (bare != text or host):
        # The C reader may be the only obstacle. Keep what it did read.
        kept = {
            k: v
            for k, v in (outcome[0].report.get("config") or {}).items()
            if v is not None and k not in ("clkdiv", "sync_bypass", "irq_roles", "tolerance_ppm")
        }
        for key in ("sync_mask", "open_drain", "output_invert", "initial_isr", "initial_x", "initial_y"):
            if not kept.get(key):
                kept.pop(key, None)
        again = settle(bare, {**kept, **{k: v for k, v in given.items() if k != "params"}}, None)
        if again[0].verdict in RUNS:
            notes.append(
                "The converter could not follow all of the C setup code, so the race uses the settings "
                "it could read and the ones listed as assumed."
            )
            assumed = {**outcome[3], **again[3]}
            assumed.pop("params", None)
            outcome = (*again[:3], assumed)
    return (p, *outcome, notes)


# --- the two machines ---------------------------------------------------------------


class Racer:
    """One model with its own FIFOs. advance() runs to the end of one program tick."""

    def __init__(self, words, host_mode, seed):
        self.words, self.host_mode = words, host_mode
        self.sent = self.gaps = 0
        self.seed, self.due = seed, None
        self.stopped = None
        self.current = 0

    def service(self):
        starved = self.host_mode == "slow"
        if not starved or self.due == 0:
            for _ in range(1 if starved else self.tx_depth - len(self.sm.tx)):
                if self.words:
                    self.sm.tx.append(self.words[self.sent % len(self.words)])
                    self.sent += 1
            if not starved or self.sm.rx:
                self.sm.rx.clear()
            self.due = None
        elif self.due is not None:
            self.due -= 1

    def tick(self, gpio):
        """One tick. Returns (stall, pushed)."""
        self.service()
        stall, pushed = self.step(gpio)
        if stall in FIFO_STALLS and self.host_mode == "slow" and self.due is None:
            self.gaps += 1
            self.due = random.Random(self.seed * 7919 + self.gaps).randrange(2, 24)
        return stall, pushed


class RP2040(Racer):
    def __init__(self, p, config, deferred, tx, *args):
        super().__init__(*args)
        meta = p.meta
        ss = meta["sideset"] or dict(size=0, optional=False, pindirs=False)
        origin = max(meta["origin"], 0)
        words = [w + origin if w < 0x2000 else w for w in p.words]
        settings = {k: config[k] for k in RP_KEYS if config.get(k) is not None}
        settings.setdefault("set_count", 0)
        side = ss["size"] - ss["optional"]
        self.sm = StateMachine(
            words, origin=origin, wrap_target=meta["wrapTarget"], wrap=meta["wrap"], side_count=side,
            optional=ss["optional"], side_pindirs=ss["pindirs"], pins=config.get("initial_pins") or 0,
            directions=config.get("initial_dirs") or 0, **settings,
        )  # fmt: skip
        for name in ("x", "y", "isr", "osr"):
            value = config.get("initial_" + name)
            if value is not None:
                setattr(self.sm, name, value)
                if name == "osr":
                    self.sm.shifted_out = 0
        self.sm.tx.extend(tx)
        self.origin, self.tx_depth = origin, self.sm.tx_depth
        self.invert, self.drain = config.get("output_invert") or 0, config.get("open_drain") or 0
        self.visited = set()
        if deferred:
            i = deferred[1]
            bits = i.delay
            if i.side is not None:
                bits |= i.side << (5 - ss["size"]) | (16 if ss["optional"] else 0)
            self.sm.exec(i.op << 13 | bits << 8 | i.arg)

    def step(self, gpio):
        sm = self.sm
        if not sm.delay:
            self.current = -1 if sm.injected is not None else sm.pc - self.origin
        sm.tick(gpio)
        if sm.retired is not None:
            self.visited.add(sm.retired)
        return sm.stall, sm.pushed

    def pads(self, pin):
        value = ((self.sm.pins ^ self.invert) >> pin) & 1
        direction = (self.sm.directions >> pin) & 1
        if (self.drain >> pin) & 1 and value:
            direction = 0
        return ("1" if value else "0") if direction else "z"


class Dioscuri(Racer):
    tx_depth, fault_ticks = 4, 0

    def __init__(self, result, tx, fault, *args):
        super().__init__(*args)
        report = result.report
        self.mapping = report["pin_map"]
        self.sm = engine = Engine(imem_addr_w=6)
        self.origin = origin = report["layout"]["origin"]
        words = list(result.words)
        if fault is not None and 0 <= fault < len(words):
            before = words[fault]
            words[fault] = _break(before, bool(report["registers"]["EXECCTRL"] & 0x8000))
            self.fault_ticks = 1 if words[fault] > before else -1
        engine.imem[origin : origin + len(words)] = words
        registers = {k: v for k, v in report["registers"].items() if v is not None}
        registers["DIVIDER"] = 1  # one core clock per tick; the rate is reported separately
        for register, value in registers.items():
            engine.step(word_write=(SELECTORS[register], value))
        engine.step(control=RESUME if {"ISR", "OSR", "X", "Y"} & registers.keys() else START)
        engine.tx.extend(tx)
        if (report.get("startup") or {}).get("kind") == "jmp":
            engine.step()  # documented: the entry jump costs one tick before the first instruction

    def step(self, gpio):
        engine = self.sm
        if not engine.running:
            self.stopped = self.stopped or "Dioscuri stopped on an instruction it does not support."
            return None, None
        inputs = 0
        for pin, port in self.mapping.items():
            if port["input"] is not None:
                inputs |= ((gpio >> pin) & 1) << port["input"]
        if not engine.delay_left:
            self.current = -1 if engine.pending_exec is not None else engine.pc - self.origin
        engine.step(inputs)
        effect = engine.last_attempt[2] if engine.last_attempt else None
        return (effect.stall, effect.push_rx) if effect else (None, None)

    def pads(self, pin):
        index = self.mapping[pin]["output"]
        value = (self.sm.pins >> index) & 1
        direction = ((self.sm.directions | 255) >> index) & 1
        if (self.sm.open_drain >> index) & 1 and value:
            direction = 0
        return ("1" if value else "0") if direction else "z"


def _break(word, sideset):
    """Injected fault: hold this instruction for one more tick (or one fewer at the limit)."""
    top = 7 if sideset else 31
    delay = (word >> 8) & top
    return word & ~(top << 8) | (delay + 1 if delay < top else delay - 1) << 8


# --- stimulus --------------------------------------------------------------------------

INPUTS = ("auto", "random", "serial", "square", "high", "low")
_TEXT = b"Dioscuri"


def tx_words(spec, config):
    """Parse "0x55, 7, 'text'" or build a preset. Text is placed where the shift direction sends it."""
    width = config.get("pull_threshold") or 32
    left = config.get("out_right") is False and config.get("autopull")

    def place(value):
        return (value << (32 - width)) & 0xFFFFFFFF if left else value & 0xFFFFFFFF

    if spec in ("text", "", None):
        size = max(1, width // 8) if config.get("autopull") else 1
        data = _TEXT * size
        return [place(int.from_bytes(data[i : i + size], "big" if left else "little") % (1 << width))
                for i in range(0, len(_TEXT) * size, size)]  # fmt: skip
    if spec == "small":
        return [3, 9, 5, 1, 12, 7, 2, 15]
    if spec == "random":
        rng = random.Random(2040)
        return [rng.getrandbits(32) for _ in range(64)]
    words = []
    for token in re.findall(r"'[^']*'|\"[^\"]*\"|[^\s,]+", str(spec)):
        if token[0] in "'\"":
            words += [place(b) for b in token[1:-1].encode()]
            continue
        try:
            value = int(token, 0)
        except ValueError:
            raise RaceError(f"“{token[:20]}” in the TX words is not a number. Use 0x55, 85 or 'text'.") from None
        if not -(1 << 31) <= value < 1 << 32:
            raise RaceError(f"TX word {token[:20]} does not fit in 32 bits.")
        words.append(value & 0xFFFFFFFF)
    if not words or len(words) > 512:
        raise RaceError("Give between 1 and 512 TX words.")
    return words


def input_levels(kind, ticks, pins, seed, period=8):
    """The level of all GPIOs at each program tick, the same for both models."""
    period = max(1, min(4096, int(period)))
    if kind == "high":
        return [(1 << 30) - 1] * ticks
    if kind == "low":
        return [0] * ticks
    if kind == "square":  # each further input at half the rate, so pairs see all four phases
        order = {pin: n for n, pin in enumerate(pins)}
        return [sum(((t // (period << n)) & 1) << pin for pin, n in order.items()) for t in range(ticks)]
    if kind == "serial":  # 8N1, LSB first, idle high, on every input
        frames = []
        for byte in _TEXT:
            frames += [1, 1, 0] + [(byte >> n) & 1 for n in range(8)] + [1]
        full = (1 << 30) - 1
        return [full * frames[(t // period) % len(frames)] for t in range(ticks)]
    rng, out = random.Random(seed), []
    while len(out) < ticks:
        out.extend([rng.getrandbits(30)] * rng.choice((1, 2, 3, 5, 8, 13, 40)))
    return out[:ticks]


def _pick_stimulus(make, inputs_used, pulls, tx, kind, config, pins, seed, period):
    """For "auto": the preset that gets the RP2040 model through most of the program."""
    options_tx = [tx] if tx != "auto" else ["text", "small", "random"] if pulls else ["text"]
    options_in = [kind] if kind != "auto" else ["serial", "random", "square"] if inputs_used else ["low"]
    best = None
    for t in options_tx:
        words = tx_words(t, config)
        for k in options_in:
            racer, ticks = make(words), 700
            levels, edges, pushes, last = input_levels(k, ticks, pins, seed, period), 0, 0, None
            try:
                for gpio in levels:
                    _, pushed = racer.tick(gpio)
                    pushes += pushed is not None
                    state = racer.sm.pins, racer.sm.directions
                    edges += state != last
                    last = state
            except (KeyError, ValueError):
                pass
            score = (len(racer.visited), min(edges, 40) + min(pushes, 40))
            if best is None or score > best[0]:
                best = (score, t, k)
    return best[1], best[2]


# --- the race ---------------------------------------------------------------------------


def _output_pins(p, code, config):
    n, pins = _needs(p, code), set()
    for group in ("out", "set", "side"):
        base = config.get(group + "_base")
        width = n[group] if group == "side" else config.get(group + "_count")
        if n[group] and base is not None and width:
            pins.update(pin for pin in range(base, base + width) if pin < 30)
    return sorted(pins)


def _input_pins(p, code, config):
    n, pins = _needs(p, code), set()
    base = config.get("in_base")
    if base is not None:
        pins.update(range(base, min(30, base + max(min(n["read"], 8), n["waits"]))))
    if n["jmp"] and config.get("jmp_pin") is not None:
        pins.add(config["jmp_pin"])
    pins.update(i.idx for i in code if i.op == 1 and i.sel & 3 == 0 and i.idx < 30)
    return sorted(pins)


def _chip_pin(port):
    if port is None:
        return None
    if port["output"] is not None:
        return f"uo[{port['output']}]" if port["output"] < 8 else f"uio[{port['output'] - 4}]"
    return f"ui[{port['input'] + 6}]" if port["input"] < 2 else f"uio[{port['input'] + 2}]"


def _run(a, b, levels, pins, ticks, align):
    """Columns of the shared clock. With align, a tick one model spends waiting on its
    FIFO holds the other model still, and is marked as a wait, not as a mismatch."""
    la, lb = {p: [] for p in pins}, {p: [] for p in pins}
    out = dict(wait_a=[], wait_b=[], at_a=[], at_b=[], index=[])
    rx_a, rx_b, bad, stalls = [], [], [], {}
    stop = None

    def column(index, wa, wb):
        for pin in pins:
            la[pin].append(a.pads(pin))
            lb[pin].append(b.pads(pin) if b else "-")
        out["wait_a"].append("1" if wa else "0")
        out["wait_b"].append("1" if wb else "0")
        out["at_a"].append(a.current)
        out["at_b"].append(b.current if b else None)
        out["index"].append(index)

    index = 0
    while len(out["index"]) < ticks and index < len(levels):
        gpio = levels[index]
        who = "RP2040"
        try:
            stall_a, push_a = a.tick(gpio)
            who = "Dioscuri"
            stall_b, push_b = b.tick(gpio) if b else (None, None)
        except (KeyError, ValueError):
            stop = f"The {who} model ran into memory with no program in it at tick {len(out['index'])}."
            break
        if stall_a and stall_a not in FIFO_STALLS:
            stalls[stall_a] = stalls.get(stall_a, 0) + 1
        if align and b:
            for _ in range(200):
                wa, wb = stall_a in FIFO_STALLS, stall_b in FIFO_STALLS
                if wa == wb and not wa:
                    break
                column(index, wa, wb)
                if wa:
                    stall_a, push_a = a.tick(gpio)
                if wb:
                    stall_b, push_b = b.tick(gpio)
            else:
                stop = "One model never got past a FIFO wait."
                break
        column(index, not align and stall_a in FIFO_STALLS, not align and stall_b in FIFO_STALLS)
        t = len(out["index"]) - 1
        if push_a is not None:
            rx_a.append([t, push_a])
        if push_b is not None:
            rx_b.append([t, push_b])
        if b:
            why = [f"GPIO {pin}" for pin in pins if la[pin][t] != lb[pin][t]]
            if push_a != push_b:
                why.append("RX word")
            if a.sm.irq != b.sm.irq:
                why.append("IRQ flag")
            if why:
                bad.append([t, why])
            if b.stopped:
                stop = b.stopped
                break
        index += 1
    out["a"] = {p: "".join(v) for p, v in la.items()}
    out["b"] = {p: "".join(v) for p, v in lb.items()} if b else None
    out["wait_a"], out["wait_b"] = "".join(out["wait_a"]), "".join(out["wait_b"])
    out.update(rx_a=rx_a, rx_b=rx_b, mismatches=bad, stop=stop, stalls=stalls, ticks=len(out["index"]))
    return out


def programs(text):
    """Names in the file, for the program menu."""
    try:
        return [p.name for p in read_programs(text)[1]]
    except ValueError as exc:
        raise RaceError(str(exc)[0].upper() + str(exc)[1:] + ".") from exc


def race(text, name=None, settings=None, *, host=None, ticks=2000, tx="auto", inputs="auto", period=8,
         host_mode="fed", align=True, fault=None, seed=1):  # fmt: skip
    """Race one program. Returns plain JSON data for the page."""
    ticks = max(16, min(MAX_TICKS, int(ticks)))
    if inputs not in INPUTS or host_mode not in ("fed", "slow"):
        raise RaceError("Unknown input pattern or host mode.")
    try:
        p, result, deferred, used, assumed, notes = prepare(text, name, settings, host)
    except RaceError:
        raise
    except (ValueError, TypeError, OverflowError) as exc:
        raise RaceError(f"The converter could not read this: {exc}.") from exc
    report = result.report
    config = report.get("config") or {}
    code = [decode(w, p.meta["sideset"]) for w in p.words]
    runs = result.verdict in RUNS
    mapping = report["pin_map"]
    # A forced image is only worth racing once its pins and registers are known.
    can_race = (
        result.words is not None
        and bool(report.get("layout"))
        and all(report["registers"].get(k) is not None for k in ("SHIFTCTRL", "EXECCTRL"))
        and (bool(mapping) or not (_output_pins(p, code, config) or _input_pins(p, code, config)))
    )
    unknown = [k for k in RP_KEYS if k in config and config[k] is None]
    response = dict(
        name=p.name, verdict=result.verdict, runs=runs, raced=can_race, notes=notes,
        reasons=[r for r in report["reasons"]], conditions=report["conditions"], rate=report["rate"],
        assumed=assumed, given=sorted(settings or {}),
        settings={k: v for k, v in config.items() if v is not None and k not in ("irq_roles", "clkdiv")},
        converter_assumptions=[str(a.get("message", a)) if isinstance(a, dict) else str(a)
                               for a in report.get("assumptions") or []],
        asm=result.asm, words=result.words, programs=[q.name for q in read_programs(text)[1]],
        source_lines=list(p.lines), size=[len(p.words), len(result.words or [])],
        chip_lines=(report.get("layout") or {}).get("source_lines"), trace=None,
    )  # fmt: skip
    if unknown or any(r["code"] in ("reserved", "rp2350", "source_size", "config", "boundary") for r in report["reasons"]):
        return response
    pins = sorted(q for q, port in mapping.items() if port["output"] is not None) if can_race else _output_pins(p, code, config)
    in_pins = _input_pins(p, code, config)
    preload = report.get("initial_tx") or []
    pulls = any(i.op == 3 or i.op == 4 and i.arg & 128 for i in code)

    def rp(words, mode=host_mode):
        return RP2040(p, config, deferred, preload, words, mode, seed)

    try:
        chosen_tx, chosen_in = _pick_stimulus(
            lambda words: rp(words, "fed"), bool(in_pins), pulls, tx, inputs, config, in_pins, seed, period
        )
        words = tx_words(chosen_tx, config)
        levels = input_levels(chosen_in, ticks + 8, in_pins, seed, period)
        a = rp(words)
    except RaceError:
        raise
    except (ValueError, TypeError, KeyError) as exc:
        response["notes"].append(f"The RP2040 model cannot run this setup: {exc}")
        return response
    b = Dioscuri(result, preload, fault, words, host_mode, seed) if can_race else None
    trace = _run(a, b, levels, pins, ticks, align)
    trace["inputs"] = {pin: "".join(str((levels[i] >> pin) & 1) for i in trace["index"]) for pin in in_pins}
    del trace["index"]
    trace["pins"] = [dict(gpio=pin, chip=_chip_pin(mapping.get(pin)), role=_role(pin, p, code, config)) for pin in pins]
    trace["in_pins"] = [dict(gpio=pin, chip=_chip_pin(mapping.get(pin))) for pin in in_pins]
    trace.update(tx=chosen_tx, tx_words=words[:16], input_kind=chosen_in, uses_tx=pulls, uses_in=bool(in_pins),
                 reached=[len(a.visited), len(p.words)], fault=fault, fault_ticks=b.fault_ticks if b else 0, align=align,
                 edges=sum(x != y for pin in pins for x, y in zip(trace["a"][pin], trace["a"][pin][1:])))  # fmt: skip
    response["trace"] = trace
    return response


def _role(pin, p, code, config):
    n, roles = _needs(p, code), []
    for group in ("out", "set", "side"):
        base = config.get(group + "_base")
        width = n[group] if group == "side" else config.get(group + "_count")
        if n[group] and base is not None and width and base <= pin < base + width:
            roles.append("side-set" if group == "side" else group)
    return " + ".join(roles)


def race_json(request):
    """The page's entry point: JSON in, JSON out, errors as data."""
    try:
        return json.dumps(dict(ok=True, result=race(**json.loads(request))))
    except RaceError as exc:
        return json.dumps(dict(ok=False, error=str(exc)))
