"""IBM 3270 coax firmware at the package pins, usable with RTL and functional gates.

Every clock is also compared with the independent Python reference model.
Needs the 64-word IMEM build. One clock here stands for 21.2 ns of line time.
"""
from collections import deque
from fractions import Fraction
import random

import cocotb
from cocotb.triggers import Timer

from test import (Host, ROOT, CTRL, DEBUG, DIVIDER, EXEC, IRQ, LEVEL, PINCTRL, PINS, RX, SHIFT,
                  STATUS, TX, check_frames)
from test_dual_pio import OWNER, select
import coax
from pio_reference import Chip
from pioasm import assemble

NS = 20
HALF, BIT = 10, 20            # clocks
JITTER = 33                   # ns here; 35 ns at the real clock
DEADLINE = 259                # clocks: 5.5 us
SIZES = {"tx": 25, "rx": 30, "terminal": 64}
PROGRAMS = {name: assemble((ROOT / "examples" / f"coax_{name}.asm").read_text(), imem64=True)
            for name in SIZES}


class Bench(Host):
    """Host bus plus the coax line. With `bus` set, the receiver also hears our own output,
    as it would on a shared cable."""

    def __init__(self, dut):
        super().__init__(dut)
        self.model = Chip(imem_addr_w=6)
        self.edges = deque()          # (time in ns, level) driven by the far end
        self.driven = 0
        self.shared = False
        self.command = 0
        self.random = random.Random(3270)

    def control(self, value):
        self.command = value
        super().control(value)

    @property
    def now(self):
        return len(self.samples)

    async def tick(self, count=1):
        for _ in range(count):
            time = self.now * NS
            while self.edges and self.edges[0][0] <= time:
                self.driven = self.edges.popleft()[1]
            line = self.driven
            if self.shared and self.samples and self.samples[-1] & 2:
                line |= self.samples[-1] & 1
            ui = self.command | (line << 6)
            self.dut.clk.value = 0
            self.dut.ui_in.value = ui
            await Timer(10, unit="ns")
            uio, ena, rst_n = (int(getattr(self.dut, name).value) for name in ("uio_in", "ena", "rst_n"))
            expected = self.model.step(ui, uio, ena=bool(ena), rst_n=bool(rst_n))
            self.dut.clk.value = 1
            await Timer(10, unit="ns")
            uo, oe = int(self.dut.uo_out.value), int(self.dut.uio_oe.value)
            assert (uo, oe) == (expected.uo, expected.uio_oe), f"model differs at clock {self.now}"
            if oe & 15:
                assert (int(self.dut.uio_out.value) ^ expected.uio_out) & 15 == 0, "host read differs"
            self.samples.append(uo)

    async def program(self, engine, name, *, execctrl, pinctrl=0):
        await select(self, engine)
        await self.write_word(SHIFT, 0)
        await self.write_word(EXEC, execctrl)
        await self.write_word(PINCTRL, pinctrl)
        if pinctrl:
            await self.write_word(PINS, 0)
        await self.load(PROGRAMS[name])
        await self.write(CTRL, 1)

    def drive(self, levels, *, start=None, phase=0, rate=0, jitter=0, extreme=False):
        """Put half-bit levels on the line. jitter is the largest error of each edge in ns.
        Returns the clock at which the last half bit ends."""
        start = self.now + 8 if start is None else start
        period = Fraction(HALF * NS) * (1 + Fraction(rate))
        previous = 0
        for index, level in enumerate(levels + [0]):
            if level != previous:
                offset = (self.random.choice((-jitter, jitter)) if extreme
                          else self.random.randint(-jitter, jitter))
                self.edges.append((start * NS + phase + index * period + offset, level))
                previous = level
        return start + len(levels) * HALF

    async def take(self):
        """One word from the selected engine's RX FIFO, or None."""
        if not await self.read(LEVEL) >> 4:
            return None
        return await self.read_word(RX)

    async def frame(self, timeout=3000):
        """One frame from coax_rx: its words, without the end marker."""
        result, deadline = [], self.now + timeout
        while True:
            assert self.now < deadline, f"no end of frame after {result}"
            word = await self.take()
            if word is None:
                await self.tick(20)
            elif word == coax.END:
                return result
            else:
                result.append(word)
                deadline = self.now + timeout

    async def feed(self, words):
        for word in words:
            while await self.read(LEVEL) & 15 == 4:
                await self.tick(20)
            await self.write_word(TX, word)


def waveform(words):
    """uo[1:0] for one transmitted frame: enable on uo[1], data on uo[0]."""
    return [2 | level for level in coax.frame(words) for _ in range(HALF)]


def sent_frames(samples, start=0):
    """Every transmission seen on the pins, as (first clock, levels while enabled)."""
    result, cursor = [], start
    while cursor < len(samples):
        if samples[cursor] & 2:
            end = cursor
            while end < len(samples) and samples[end] & 2:
                end += 1
            result.append((cursor, [sample & 3 for sample in samples[cursor:end]]))
            cursor = end
        else:
            assert samples[cursor] & 3 == 0, f"data high with the driver off at clock {cursor}"
            cursor += 1
    return result


def random_words(seed, count):
    rng = random.Random(seed)
    return [rng.randrange(1024) for _ in range(count)]


def received(words):
    return [coax.received(word) for word in words]


@cocotb.test()
async def coax_hex_files_and_sizes(dut):
    for name, words in PROGRAMS.items():
        text = (ROOT / "examples" / f"coax_{name}.hex").read_text()
        assert [int(line, 16) for line in text.split()] == words, name
        assert len(words) == SIZES[name]
    assert PROGRAMS["terminal"][32] == assemble("set y, 11")[0]      # page 1 begins here
    await Bench(dut).reset()


async def check_transmit(h, frames):
    await h.reset()
    await h.program(0, "tx", execctrl=coax.TX_EXEC, pinctrl=coax.TX_PINCTRL)
    for words in frames:
        mark = h.now
        await h.feed(coax.transmit_words(words))
        while not (sent := sent_frames(h.samples, mark)) or h.now < sent[0][0] + len(waveform(words)) + 8:
            await h.tick(50)
        (_, levels), = sent_frames(h.samples, mark)
        assert levels == waveform(words), words[:4]
    assert await h.read(DEBUG) == 0 and not await h.read(STATUS) & 4


@cocotb.test()
async def coax_tx_exact_waveforms(dut):
    await check_transmit(Bench(dut), [[coax.POLL], [coax.TTAR], [0x3ff], [0x2aa], [0x155],
                                      [coax.command(0x0c)] + [coax.data_word(b) for b in b"DIOSCURI 3270"],
                                      random_words(1, 40)])


@cocotb.test()
async def coax_tx_every_data_value_in_one_frame(dut):
    await check_transmit(Bench(dut), [list(range(1024))])


@cocotb.test()
async def coax_rx_rates_and_phases(dut):
    h = Bench(dut)
    await h.reset()
    await h.program(1, "rx", execctrl=coax.RX_EXEC)
    for index, (phase, rate) in enumerate((phase, rate) for phase in (0, 3, 7, 11, 15, 19)
                                          for rate in ("-0.0001", "0.0001")):
        words = [coax.POLL, 0, 0x3ff] if index % 2 else random_words(index, 4)
        h.drive(coax.frame(words), phase=phase, rate=rate)
        assert await h.frame() == received(words), (phase, rate)
        assert await h.read(IRQ) == 0
    assert await h.read(DEBUG) == 0


@cocotb.test()
async def coax_rx_edge_jitter(dut):
    h = Bench(dut)
    await h.reset()
    await h.program(1, "rx", execctrl=coax.RX_EXEC)
    for index in range(24):
        words = random_words(100 + index, 12)
        h.drive(coax.frame(words), phase=index % 20, jitter=JITTER,
                rate="0.0001" if index % 2 else "-0.0001")
        assert await h.frame() == received(words), index
        assert await h.read(IRQ) == 0
    for index in range(6):                        # every edge at one extreme or the other
        words = random_words(200 + index, 64)
        h.drive(coax.frame(words), phase=3 * index, jitter=JITTER, extreme=True)
        assert await h.frame() == received(words), index
        assert await h.read(IRQ) == 0


@cocotb.test()
async def coax_rx_long_frame(dut):
    h = Bench(dut)
    await h.reset()
    await h.program(1, "rx", execctrl=coax.RX_EXEC)
    words = random_words(9, 256)
    h.drive(coax.frame(words), phase=5, rate="0.0001", jitter=JITTER)
    assert await h.frame() == received(words)
    assert await h.read(IRQ) == 0 and await h.read(DEBUG) == 0


@cocotb.test()
async def coax_rx_broken_frames_and_recovery(dut):
    h = Bench(dut)
    await h.reset()
    await h.program(1, "rx", execctrl=coax.RX_EXEC)

    async def recovers():
        await h.tick(100)
        words = random_words(h.now, 3)
        h.drive(coax.frame(words))
        assert await h.frame() == received(words)
        assert await h.read(IRQ) == 0

    good = coax.frame([coax.POLL, 0x3ff, 5])
    start = len(coax.QUIESCE + coax.VIOLATION)
    for cut in (start + 7, start + 24 + 12, start + 48 + 2):    # the line dies inside a word
        h.drive(good[:cut])
        words = await h.frame()
        assert words == received([coax.POLL, 0x3ff, 5])[:len(words)] and len(words) < 3, cut
        assert await h.read(IRQ) == coax.BAD_IRQ, cut
        await h.write(IRQ, coax.BAD_IRQ)
        await recovers()
    short = coax.QUIESCE + [0, 0, 1, 1] + good[start:]     # violation only one bit long
    end = h.drive(short)
    await h.tick(end - h.now + 200)
    assert await h.read(LEVEL) == 0 and await h.read(IRQ) == 0
    # Its two high ending bits look like a violation, so the next frame's quiesce is
    # first taken for a word. That is reported, and the frame itself still arrives.
    words = random_words(77, 3)
    h.drive(coax.frame(words))
    assert await h.frame() == []
    assert await h.read(IRQ) == coax.BAD_IRQ
    await h.write(IRQ, coax.BAD_IRQ)
    assert await h.frame() == received(words)
    assert await h.read(IRQ) == 0
    await recovers()
    h.drive(coax.frame([1, 2, 3, 4, 5, 6]))                 # nobody reads
    await h.tick(2200)
    assert await h.read(LEVEL) == 0x40 and await h.read(DEBUG) == 4
    assert [await h.read_word(RX) for _ in range(4)] == received([1, 2, 3, 4])
    await h.write(DEBUG, 4)
    await recovers()


@cocotb.test()
async def coax_transmitter_and_receiver_on_both_engines(dut):
    h = Bench(dut)
    await h.reset()
    await h.program(0, "tx", execctrl=coax.TX_EXEC, pinctrl=coax.TX_PINCTRL)
    await h.program(1, "rx", execctrl=coax.RX_EXEC)
    h.shared = True
    for words in ([coax.POLL], random_words(2, 3), [0, 0x3ff, 0x200, 1]):
        await select(h, 0)
        await h.feed(coax.transmit_words(words))
        await select(h, 1)
        assert await h.frame() == received(words)
        assert await h.read(IRQ) == 0
        await h.tick(100)


async def terminal(h, engine=0):
    await h.program(engine, "terminal", execctrl=coax.TERMINAL_EXEC, pinctrl=coax.TX_PINCTRL)
    h.shared = True


async def reply_to(h, words, *, host=None, expected, phase=0, rate=0, jitter=0):
    """Send a controller frame, let `host` supply a reply, and check the reply's every clock.
    Returns the clocks from the end of the controller's frame to the first reply clock."""
    mark = h.now
    end = h.drive(coax.frame(words), phase=phase, rate=rate, jitter=jitter)
    got = []
    if host is not None:
        while len(got) < len(words):
            word = await h.take()
            if word is not None:
                got.append(word)
        await h.feed(host)
    while h.now < end + 400 + len(waveform(expected)):
        word = await h.take()
        if word is None:
            await h.tick(20)
        else:
            got.append(word)
    assert got == received(words), words
    ours = sent_frames(h.samples, mark)
    assert len(ours) == 1, len(ours)
    first, levels = ours[0]
    want = waveform(expected)
    wrong = next((i for i, (a, b) in enumerate(zip(levels, want)) if a != b), None)
    assert levels == want, f"reply differs at {wrong} of {len(want)}, {len(levels)} seen: {levels[wrong or 0:][:60]}"
    assert await h.read(IRQ) == coax.FRAME_IRQ
    await h.write(IRQ, coax.FRAME_IRQ)
    latency = first - end
    assert 20 <= latency <= DEADLINE, latency
    return latency


@cocotb.test()
async def coax_terminal_answers_polls_by_itself(dut):
    h = Bench(dut)
    await h.reset()
    await terminal(h)
    latencies = []
    for index in range(10):
        latencies.append(await reply_to(h, [coax.POLL], expected=[coax.TTAR], phase=index * 2,
                                        rate="0.0001" if index % 2 else "-0.0001", jitter=JITTER))
    keystroke = coax.data_word(0x60)
    await h.feed(coax.transmit_words([keystroke]))          # queued before the poll
    latencies.append(await reply_to(h, [coax.POLL], expected=[keystroke]))
    latencies.append(await reply_to(h, [coax.POLL], expected=[coax.TTAR]))
    dut._log.info("POLL reply latency %d to %d clocks (%.2f to %.2f us)", min(latencies),
                  max(latencies), min(latencies) / 47.1748, max(latencies) / 47.1748)
    assert max(latencies) - min(latencies) <= 8


@cocotb.test()
async def coax_terminal_passes_other_commands_to_the_host(dut):
    h = Bench(dut)
    await h.reset()
    await terminal(h)
    ttar = coax.transmit_words([coax.TTAR])
    write = [coax.command(0x0c)] + [coax.data_word(b) for b in b"HELLO 3270"]
    latency = await reply_to(h, write, host=ttar, expected=[coax.TTAR])
    status = [coax.data_word(b) for b in (0x80, 0x01, 0x55)]
    latency = max(latency, await reply_to(h, [coax.command(0x0d)], host=coax.transmit_words(status),
                                          expected=status))
    dut._log.info("Host reply latency up to %d clocks (%.2f us) with an idle host", latency,
                  latency / 47.1748)
    # A queued keystroke, then the acknowledgement the controller asks for after it.
    keystroke = coax.data_word(0x21)
    await h.feed(coax.transmit_words([keystroke]) + ttar)
    await reply_to(h, [coax.POLL], expected=[keystroke])
    await reply_to(h, [coax.command(0x11)], expected=[coax.TTAR])     # POLL_ACK
    # A frame that dies part way gets no reply, and the next poll is answered.
    mark = h.now
    h.drive(coax.frame([coax.POLL])[:len(coax.QUIESCE + coax.VIOLATION) + 9])
    await h.tick(600)
    assert not sent_frames(h.samples, mark)
    assert await h.read(IRQ) == coax.BAD_IRQ
    await h.write(IRQ, coax.BAD_IRQ)
    while await h.take() is not None:
        pass
    await reply_to(h, [coax.POLL], expected=[coax.TTAR])


@cocotb.test()
async def coax_terminal_beside_a_uart_on_the_other_engine(dut):
    h = Bench(dut)
    await h.reset()
    await h.write_word(OWNER, 0x0c)                       # uo[3:2] belong to engine 1
    await select(h, 1)
    await h.write_word(DIVIDER, 31)
    await h.write_word(SHIFT, 3)
    await h.write_word(PINCTRL, 2 | 1 << 3 | 2 << 8 | 2 << 11)
    await h.write_word(PINS, 1 << 2)
    await h.load((ROOT / "examples" / "uart_v0.asm").read_text())
    await terminal(h)
    mark, message = h.now, b"\x55\xa6\x00\xff"
    for index, byte in enumerate(message):
        await select(h, 1)
        await h.write_word(TX, byte)
        await h.write(CTRL, 1)
        await select(h, 0)
        for poll in range(2):
            await reply_to(h, [coax.POLL], expected=[coax.TTAR], phase=5 * poll + index)
        await select(h, 1)
        await h.done(2000)
    check_frames([sample >> 2 & 1 for sample in h.samples[mark - 1:]], message, 14 * 31)
