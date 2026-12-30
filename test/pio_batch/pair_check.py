#!/usr/bin/env python3
"""Run two-state-machine .pio programs on both engines, with a pad as the flag.

The RP2040 programs signal each other through a shared IRQ. The chip has no
shared IRQ, but a bidirectional pad that one engine drives is also an input to
the other. This replaces only the shared IRQ instructions with that pad and
compares every pin with the original programs on RP2040 models that share IRQs.

    python3 test/pio_batch/pair_check.py SOURCES --model
    python3 test/pio_batch/pair_check.py SOURCES
    python3 test/pio_batch/pair_check.py SOURCES --gates NETLIST PDK_ROOT

Set PIO_PAIR_ONLY to a regular expression to run some cases. Partial runs print
their rows and do not rewrite the result file.

--model uses tools/pio_reference.py alone. The others also run the RTL or the
released netlist, compared with that model on every clock. Simulation only: the
pad is modelled as returning the driven level with no analog delay.
"""

from dataclasses import replace
import json
import os
from pathlib import Path
import random
import re
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE), str(ROOT / "test"), str(ROOT / "tools")]

import pioasm  # noqa: E402
from pio_reference import Chip  # noqa: E402
from rp2040_pio_model import StateMachine  # noqa: E402
from run import strip_c  # noqa: E402
from tools.pio_convert_frontend import Instruction, decode, read_programs  # noqa: E402

FLAG_OUT, FLAG_IN = 9, 3  # uio[5]: output 9 is also input 3
VGA = "PicoVGA/_picovga/vga.pio"
SD = "pico-extras/src/rp2_common/pico_sd_card/sd_card.pio"
USB = "Pico-PIO-USB/src/usb_rx.pio"


def published(sources, file, name):
    _, programs = read_programs(strip_c((Path(sources) / file).read_text()))
    return next(p for p in programs if p.name == name)


def extra_delay(words, labels, extra):
    words = list(words)
    for label, delay in extra.items():
        words[labels[label]] |= delay << 8
    return words


def relocate(words, origin):
    return [word + origin if word >> 13 == 0 else word for word in words]


def wait_pad(i):
    return replace(i, arg=(i.arg & 128) | FLAG_IN)


def port(words, sideset, edit, side=None):
    """Re-encode word for word; edit(address, instruction) changes the IRQ ones."""
    out = []
    for pc, word in enumerate(words):
        i = decode(word, sideset)
        if i.op == 4 and i.arg == 0xA0:  # as the converter: PULL is a barrier under autopull
            i = replace(i, arg=0xE0)
        i = edit(pc, i)
        assert not i.irq or i.op == 6, "a shared WAIT IRQ was left"
        out.append(pioasm.encode(i.op, i.arg, i.delay, i.side, bool(sideset or side)))
    return out


def route(out=(0, 1), set_=(0, 1), in_base=0, side=0, jmp=0):
    return (1 | out[0] << 1 | out[1] << 5 | set_[0] << 9 | set_[1] << 13 | in_base << 17
            | side << 20 | jmp << 24)


def execctrl(bottom, top, entry, side):
    return bottom | top << 5 | entry << 10 | int(side) << 15


class Pair:
    """RP2040 state machines with one shared set of IRQ flags."""

    def __init__(self, *machines):
        self.machines, self.irq = machines, 0  # (state machine, divider)

    def step(self, clock, gpio):
        old, sets, clears = self.irq, 0, 0
        for sm, divider in self.machines:
            if clock % divider == 0:
                sm.irq = old
                sm.tick(gpio)
                sets |= sm.irq & ~old
                clears |= old & ~sm.irq
        self.irq = (old | sets) & ~clears


class Bench:
    def __init__(self, dut=None, loopback=True):
        self.dut, self.loopback = dut, loopback
        self.model = Chip(imem_addr_w=6, link_capable=True)
        self.bus = self.nibble = self.external = 0
        self.oe = self.out = 0
        self.log, self.recording = [], False
        self.drive = lambda bench: 0

    async def tick(self, rst_n=1):
        if self.recording:
            self.external = self.drive(self)
        pads = (self.external >> 2) & 15
        if self.loopback:
            oe = self.oe >> 4
            pads = (pads & ~oe) | (self.out >> 4 & oe)
        ui, uio = self.bus | (self.external & 3) << 6, self.nibble | pads << 4
        if self.dut is not None:
            from cocotb.triggers import Timer
            d = self.dut
            d.rst_n.value, d.ena.value, d.ui_in.value, d.uio_in.value = rst_n, 1, ui, uio
            d.clk.value = 0
            await Timer(10, unit="ns")
        want = self.model.step(ui, uio, rst_n=bool(rst_n))
        if self.dut is not None:
            d.clk.value = 1
            await Timer(10, unit="ns")
            got = tuple(int(getattr(d, s).value) for s in ("uo_out", "uio_out", "uio_oe"))
            assert got == (want.uo, want.uio_out, want.uio_oe), (len(self.log), got, want)
        self.out, self.oe = want.uio_out, want.uio_oe
        if self.recording:
            self.log.append((want.uo | (want.uio_out & 0xF0) << 4, (want.uio_oe & 0xF0) << 4))

    async def write(self, address, value):
        for nibble in (value & 15, value >> 4):
            self.nibble, self.bus = nibble, address | 0x10
            await self.tick()
            self.bus = address
            await self.tick()

    async def select(self, engine):
        if self.model.selected != engine:
            await self.write(15, engine)

    async def word(self, engine, selector, value):
        await self.select(engine)
        if self.model.banks[engine].selector != selector:
            await self.write(5, selector)
        for i, register in enumerate((6, 7, 9, 10)):
            await self.write(register, value >> 8 * i & 255)

    async def read_rx(self, engine):
        await self.select(engine)
        if self.model.banks[engine].selector != 9:
            await self.write(5, 9)
        value = 0
        for i, register in enumerate((6, 7, 9, 10)):
            for shift in (0, 4):
                self.bus = register | 0x20
                await self.tick()
                value |= (self.out & 15) << (8 * i + shift)
                self.bus = register
                await self.tick()
        return value

    async def setup(self, engines, owner):
        for _ in range(3):
            await self.tick(rst_n=0)
        await self.tick()
        for e, (words, origin, registers) in enumerate(engines):
            await self.select(e)
            await self.write(2, origin)
            for word in words:
                await self.write(3, word & 255)
                await self.write(4, word >> 8)
            for selector, value in registers.items():
                await self.word(e, selector, value)
        await self.word(0, 0x1B, owner)

    async def run(self, clocks, queues, drive=None, on_clock=None, resume=False):
        """Fill the FIFOs, start both engines on one edge, then keep them fed."""
        queues = [list(q) for q in queues]
        rx = [[], []]
        for e in (0, 1):
            while queues[e] and len(self.model.engines[e].tx) < 4:
                await self.word(e, 8, queues[e].pop(0))
        await self.word(0, 0x1C, 3 << 4 if resume else 3)
        self.drive = drive or self.drive
        self.recording = True
        while len(self.log) < clocks:
            engines = self.model.engines
            hungry = [e for e in (0, 1) if queues[e] and len(engines[e].tx) < 4]
            full = [e for e in (0, 1) if engines[e].rx]
            if full:
                rx[full[0]].append(await self.read_rx(full[0]))
            elif hungry:
                e = min(hungry, key=lambda k: len(engines[k].tx))
                await self.word(e, 8, queues[e].pop(0))
            elif on_clock and (act := on_clock(self)):
                await act
            else:
                await self.tick()
        assert not any(e.fault for e in self.model.engines), "illegal instruction"
        return rx


def same_after_shift(want, got, limit=40):
    """The chip may start a fixed number of clocks away; nothing else may differ."""
    for shift in range(-limit, limit + 1):
        a, b = want[max(0, -shift):], got[max(0, shift):]
        n = min(len(a), len(b))
        if a[limit:n] == b[limit:n]:
            return shift
    raise AssertionError("no fixed shift makes the pins match")


# ---- PicoVGA: the sync/base program and one overlay layer -------------------

LAYERS = ("blacklayer", "whitelayer", "keylayer", "monolayer", "rlelayer")
LEAST_CPP = dict(blacklayer=(4, 3), whitelayer=(4,), keylayer=(6,), monolayer=(4, 2),
                 rlelayer=(1, 3, 2, 2, 3, 2, 3))


def layer_line(name, rng, delay, pixels):
    """One line of layer data as the host would build it, most significant first."""
    raw = [rng.choice((0, 0xFF, 0x5A, rng.getrandbits(8))) for _ in range(pixels)]
    pack = lambda b: [int.from_bytes(bytes(b[i:i + 4]), "big") for i in range(0, len(b), 4)]
    if name in ("blacklayer", "whitelayer"):
        return [delay << 16 | pixels - 1, *pack(raw)]
    if name == "keylayer":
        return [delay << 19 | 0x5A << 11 | pixels - 1, *pack(raw)]
    if name == "monolayer":
        if rng.random() < 0.5:
            return [delay << 20 | 0xC3 << 12 | 31 << 1 | 1, rng.getrandbits(32)]
        return [delay << 20 | 0xC3 << 12 | pixels - 1 << 1, *pack(raw)]
    # rlelayer: idle bytes then entry, a delay word, then tokens. Raw, run, skip, idle.
    tokens = [2, 14, *raw[:4], raw[4], 7, 1, 1, 5, raw[5], 11]
    tokens = [*tokens, *[0] * (-(len(tokens) + 2) % 4), 0, 0]
    # raw_next reads {count, address}; address 0 is idle, so padding must be pairs.
    return [1, delay, *pack(tokens)]


async def vga(bench, sources, name, divider, cpp, seed):
    rng = random.Random(seed)
    base, layer = published(sources, VGA, "vga"), published(sources, VGA, name)
    at = {k: v + 17 for k, v in base.labels.items()}
    base_words = extra_delay(relocate(base.words, 17), base.labels, dict(extra1=cpp - 2, extra2=cpp - 2))
    extras = [k for k in layer.labels if k.startswith("extra")]
    layer_words = extra_delay(layer.words, layer.labels, {
        k: max(0, cpp - LEAST_CPP[name][int(k[5:]) - 1]) for k in extras})
    top = layer.meta["wrap"]

    def lines(latency):
        r = random.Random(seed)
        a, b = [], []
        for _ in range(8):
            cmd = lambda label, n: at[label] << 27 | n
            dark = lambda n, colour: at["dark"] << 27 | n << 8 | colour
            a += [cmd("sync", 60), dark(500, 0), cmd("irqset", 0), cmd("output", 6),
                  r.getrandbits(32), r.getrandbits(32), dark(500, 9)]
            b += layer_line(name, r, r.randrange(12, 90) - latency, 8)
        return a, b

    # A pad reaches the other engine two clocks later than an IRQ would.
    latency = 2 // divider
    want_q, got_q = lines(0), lines(latency)

    def signal(pc, i):
        if i.op == 6:
            assert i.arg in (0x44, 0x04)
            return replace(i, op=7, arg=int(i.arg == 4))  # clear 4 / set 4 -> SET PINS
        return i

    chip_base = port(base_words, base.meta["sideset"], signal)
    chip_layer = port(layer_words, None, lambda pc, i: wait_pad(i) if i.irq else i)
    # Base colours on outputs 0-3 and layer colours on 4-7: one owner per pin.
    common = {0x10: 0b110, 0x13: divider}
    engines = [
        (chip_base, 17, {**common, 0x11: execctrl(27, 31, 19, True), 0x04: 0x200, 0x17: 0x300,
                         0x16: route((0, 4), (FLAG_OUT, 1), side=8)}),
        (chip_layer, 0, {**common, 0x11: execctrl(layer.meta["wrapTarget"], top, 0, False), 0x04: 0,
                         0x17: 0, 0x16: route((4, 4))}),
    ]
    await bench.setup(engines, 0x0F0)
    clocks = 9500 * divider
    await bench.run(clocks, got_q)
    got = [pins & 0x1FF for pins, _ in bench.log]

    a = StateMachine(base_words, origin=17, entry=2, wrap_target=10, wrap=14, side_count=1, side_base=8,
                     out_base=0, out_count=4, out_right=False, autopull=True, fifo_join="tx")
    b = StateMachine(layer_words, wrap_target=layer.meta["wrapTarget"], wrap=top, out_base=4, out_count=4,
                     out_right=False, autopull=True, fifo_join="tx")
    a.tx.extend(want_q[0])
    b.tx.extend(want_q[1])
    pair = Pair((a, divider), (b, divider))
    pair.irq = 1 << 4
    want = []
    for clock in range(clocks):
        pair.step(clock, 0)
        want.append(a.pins & 0x10F | b.pins & 0xF0)
    shift = same_after_shift(want, got)
    changes = lambda mask: sum(x & mask != y & mask for x, y in zip(got, got[1:]))
    assert changes(0x0F) > 20 and changes(0xF0) > 10 and changes(0x100) >= 15, (
        "too little activity", changes(0x0F), changes(0xF0), changes(0x100))
    return dict(words=[len(chip_base), len(chip_layer)], shift=shift, clocks=clocks,
                base_changes=changes(0x0F), layer_changes=changes(0xF0))


# ---- SD card command line: clock program plus command program ----------------

async def sd(bench, sources, divider, seed):
    rng = random.Random(seed)
    clk, cmd = published(sources, SD, "sd_clk"), published(sources, SD, "sd_cmd_or_dat")
    L = cmd.labels
    command, reply = rng.getrandbits(47), rng.getrandbits(46)  # both start with a 0 bit
    jmp = lambda label: L[label]
    # As sd_card.c: state + argument, then data, then the next state.
    queue = [jmp("state_send_bits") << 16 | 47, command >> 16, (command & 0xFFFF) << 16 | jmp("state_receive_bits"),
             47 << 16 | jmp("no_arg_state_waiting_for_cmd")]
    # 'IRQ set 7 side 1; IRQ clear 7 side 0' mirrors the clock, so wait on the clock pad.
    nop = lambda pc, i: Instruction(5, 0x42, i.delay, i.side) if i.op == 6 else i
    chip_clk = port(clk.words, clk.meta["sideset"], nop)
    chip_cmd = port(cmd.words, None, lambda pc, i: wait_pad(i) if i.irq else i)
    top, bottom = cmd.meta["wrap"], cmd.meta["wrapTarget"]
    await bench.setup([
        (chip_clk, 0, {0x11: execctrl(0, 1, 0, True), 0x13: divider, 0x04: 0, 0x17: 0x200, 0x16: route(side=9)}),
        (chip_cmd, 0, {0x11: execctrl(bottom, top, 0, False), 0x13: divider, 0x10: 0b1100, 0x04: 0x100, 0x17: 0,
                       0x16: route((8, 1), (8, 1), in_base=2)}),
    ], 0x100)

    class Card:
        """Reads CMD on rising clocks; answers on falling clocks after 5 idle clocks."""

        def __init__(self):
            self.bits, self.seen, self.clock, self.level = [], 0, 0, 1
            self.reply = [1] * 5 + [0] + [reply >> k & 1 for k in range(45, -1, -1)] + [1, 1]

        def step(self, clock, line, driven):
            if clock and not self.clock and driven and (self.bits or not line) and len(self.bits) < 48:
                self.bits.append(line)
            if self.clock and not clock and not driven and len(self.bits) > 47 and self.reply:
                self.level = self.reply.pop(0)
            self.clock = clock
            return self.level

    clocks = 260 * divider
    card = Card()

    def drive(b):
        pins, oe = b.log[-1] if b.log else (0, 0)
        return card.step(pins >> 9 & 1, pins >> 8 & 1, oe >> 8 & 1) << 2

    rx = await bench.run(clocks, [[], queue], drive)
    got = [(p >> 9 & 1, p >> 8 & 1, o >> 8 & 1) for p, o in bench.log]

    golden = Card()
    a = StateMachine(clk.words, side_count=1, side_base=9)
    b = StateMachine(cmd.words, wrap_target=bottom, wrap=top, out_base=8, out_count=1, set_base=8, set_count=1,
                     in_base=8, in_right=False, out_right=False, autopush=True, autopull=True, pins=0x100)
    b.tx.extend(queue)
    pair, want, line = Pair((a, divider), (b, divider)), [], [1, 1, 1]
    for clock in range(clocks):
        pair.step(clock, line[0] << 8)
        want.append((a.pins >> 9 & 1, b.pins >> 8 & 1, b.directions >> 8 & 1))
        level = golden.step(*want[-1])
        line = line[1:] + [want[-1][1] if want[-1][2] else level]
    sent = [int("".join(map(str, c.bits)), 2) for c in (card, golden)]
    assert sent == [command, command], [hex(s) for s in (*sent, command)]
    assert list(b.rx) == rx[1], (list(b.rx), rx)
    got_reply = rx[1][0]
    assert got_reply == reply >> 14, (hex(got_reply), hex(reply >> 14))  # the program drops the start bit
    return dict(words=[len(chip_clk), len(chip_cmd)], shift=same_after_shift(want, got), clocks=clocks,
                command=hex(command), reply_word=hex(got_reply))


# ---- USB low-speed receive: edge detector plus NRZI decoder ------------------

def usb_line(payload, clocks_per_bit, idle):
    """D- and D+ of a low-speed packet: SYNC, stuffed payload, SE0, idle J."""
    bits = [int(b) for byte in (0x80, *payload) for b in f"{byte:08b}"[::-1]]
    stuffed, ones = [], 0
    for bit in bits:
        stuffed.append(bit)
        ones = ones + 1 if bit else 0
        if ones == 6:
            stuffed.append(0)
            ones = 0
    level, out = 1, [(1, 0)] * idle  # J = D- high
    edges = 0.0
    for bit in stuffed:
        level ^= not bit
        edges += clocks_per_bit
        out += [(level, 1 - level)] * (idle + round(edges) - len(out))
    out += [(0, 0)] * round(2 * clocks_per_bit)
    return out + [(1, 0)] * 400


async def usb(bench, sources, rate, seed):
    rng = random.Random(seed)
    det, dec = published(sources, USB, "usb_edge_detector"), published(sources, USB, "usb_nrzi_decoder")
    payload = [0x2D, 0xFF, 0xFF, 0x00, *(rng.getrandbits(8) for _ in range(8))]
    wave = usb_line(payload, 32 / rate, 300 + seed % 7)
    # 48 MHz chip clock: detector at 12 MHz as published, decoder undivided.
    source = [decode(w) for w in det.words]
    chip_det, where = [], []
    pending = False
    for i in source:
        where.append(len(chip_det))
        if i.op == 6 and i.arg & 7 == 4 and i.delay:  # irq 4 [1] -> one tick high, one low
            chip_det += [Instruction(5, 0x42, 0, 1), Instruction(5, 0x42, 0, 0)]
        elif i.op == 6 and i.arg & 7 == 4:
            chip_det.append(Instruction(5, 0x42, 0, 1))
            pending = True
            continue
        else:
            chip_det.append(replace(i, side=0 if pending else i.side))
        pending = False
    chip_det = [replace(i, arg=i.arg & 224 | where[i.arg & 31]) if i.op == 0 else i for i in chip_det]
    chip_det = [pioasm.encode(i.op, i.arg, i.delay, i.side, True) for i in chip_det]
    chip_dec = port(dec.words, None, lambda pc, i: wait_pad(i) if i.irq else i)
    # Low speed: in pin D-, jump pin D+ for the detector; both D- for the decoder.
    # The RP2040 inverts these inputs in its pads. Here the inversion is outside.
    await bench.setup([
        (chip_det, 0, {0x11: execctrl(where[det.meta["wrapTarget"]], where[det.meta["wrap"]], 0, True),
                       0x13: 4, 0x10: 0, 0x04: 0, 0x17: 0x200, 0x16: route(side=9, in_base=0, jmp=1)}),
        (chip_dec, 0, {0x11: execctrl(dec.meta["wrapTarget"], dec.meta["wrap"], 0, False), 0x13: 1,
                       0x10: 0b1010 | 8 << 9, 0x16: route(in_base=0, jmp=0),
                       0x17: 0, 0x04: 0, 0x02: 0xFFFFFFFF}),
    ], 0)

    def drive(b):
        n = len(b.log)
        dm, dp = wave[n] if n < len(wave) else (1, 0)
        return (1 - dm) | (1 - dp) << 1

    eop = []

    def service(b):  # the host acknowledges the first end-of-packet flag to arm the detector
        if b.model.engines[0].irq & 4:
            eop.append(len(b.log))
            if len(eop) == 1:
                return b.write(12, 4)

    # RESUME keeps the preloaded OSR; the decoder shifts ones from it.
    rx = await bench.run(len(wave), [[], []], drive, service, resume=True)
    data = [w >> 24 for w in rx[1]]

    a = StateMachine(det.words, wrap_target=det.meta["wrapTarget"], wrap=det.meta["wrap"], in_base=0, jmp_pin=1,
                     in_right=False)
    b = StateMachine(dec.words, wrap_target=dec.meta["wrapTarget"], wrap=dec.meta["wrap"], in_base=0, jmp_pin=0,
                     in_right=True, autopush=True, push_threshold=8, fifo_join="rx")
    b.osr = 0xFFFFFFFF
    b.rx_depth = 1000
    pair, armed = Pair((a, 4), (b, 1)), False
    pins = [3 - (dm | dp << 1) for dm, dp in wave]
    for clock in range(len(wave)):
        pair.step(clock, pins[max(0, clock - 2)])
        if pair.irq & 4 and not armed:
            pair.irq &= ~4
            armed = True
    golden = [w >> 24 for w in b.rx]
    assert golden[1:len(payload) + 1] == payload, ("golden", golden, payload)
    assert data[1:len(payload) + 1] == payload, ("chip", data, payload)
    assert bench.model.engines[0].irq & 4 and eop[-1] > len(wave) - 400, "no end of packet"
    return dict(words=[len(chip_det), len(chip_dec)], rate=rate, clocks=len(wave), bytes=len(payload))


def cases():
    for name in LAYERS:
        # RLE needs more words per pixel than the host bus carries at 3 clocks a pixel.
        cpp = 8 if name == "rlelayer" else max(LEAST_CPP[name])
        yield f"vga+{name} div1", vga, (name, 1, cpp, 11)
        yield f"vga+{name} div2", vga, (name, 2, 8, 12)
        yield f"vga+{name} div3", vga, (name, 3, 8, 13)
    for divider in (4, 5, 125):
        yield f"sd_clk+sd_cmd div{divider}", sd, (divider, 21)
    for rate in (0.985, 1.0, 1.015):
        yield f"usb low-speed receive x{rate}", usb, (rate, 31)


async def everything(sources, dut=None, emit=print):
    rows = []
    for label, case, args in cases():
        if not re.search(os.environ.get("PIO_PAIR_ONLY", ""), label):
            continue
        bench = Bench(dut)
        try:
            row = dict(case=label, passed=True, **await case(bench, sources, *args))
        except AssertionError as error:
            row = dict(case=label, passed=False, error=str(error)[:300])
        if dut is None:  # the comparison must notice a missing flag
            try:
                await case(Bench(dut, loopback=False), sources, *args)
                row["fails_without_flag"] = False
            except AssertionError:
                row["fails_without_flag"] = True
        emit(json.dumps(row))
        rows.append(row)
    return rows


if os.environ.get("PIO_PAIR_SOURCES"):
    import cocotb

    @cocotb.test()
    async def pairs(dut):
        rows = await everything(os.environ["PIO_PAIR_SOURCES"], dut, dut._log.info)
        if not os.environ.get("PIO_PAIR_ONLY"):
            (HERE / os.environ["PIO_PAIR_RESULT"]).write_text(json.dumps(rows, indent=1) + "\n")
        assert rows
        assert all(row["passed"] for row in rows)


if __name__ == "__main__":
    sources = str(Path(sys.argv[1]).resolve())
    if "--model" in sys.argv:
        try:
            everything(sources).send(None)
        except StopIteration as done:
            sys.exit(not all(r["passed"] and r["fails_without_flag"] for r in done.value))
    else:
        import rtl
        os.environ.update(PIO_PAIR_SOURCES=sources,
                          PIO_PAIR_RESULT="pair_gate_check.json" if "--gates" in sys.argv else "pair_rtl_check.json")
        rtl.main(*sys.argv[1:], module="pair_check")
