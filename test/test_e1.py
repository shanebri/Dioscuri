"""E1/HDB3 firmware at the package pins, usable with RTL and functional gates.

Every clock is also compared with the independent Python reference model.
Needs the engine link and the 64-word IMEM build.
"""
from fractions import Fraction
import random

import cocotb
from cocotb.triggers import Timer

from test import (Host, ROOT, CTRL, DEBUG, EXEC, IRQ, LEVEL, PINCTRL, PINS, RX, SHIFT,
                  STATUS, TX)
from test_dual_pio import GROUP, OWNER, select
import e1
from pio_reference import Chip
from pioasm import assemble

NS = 20
BIT = 24                    # clocks
ROUTE, LINK_MODE = 0x16, 0x1f
BAD_MARK, NO_SIGNAL = 1, 2  # IRQ flags of the decoder
SIZES = {"encode": 32, "drive": 2, "sample": 12, "decode": 61}
PROGRAMS = {name: assemble((ROOT / "examples" / f"e1_{name}.asm").read_text(), imem64=True)
            for name in SIZES}


class Bench(Host):
    """Host bus plus the two receive lines. Pulses are (start, end) in ns, active high."""

    def __init__(self, dut):
        super().__init__(dut)
        self.model = Chip(imem_addr_w=6, link_capable=True)
        self.lines = [[], []]
        self.bus = 0
        self.random = random.Random(2048)

    def control(self, value):
        self.bus = value
        super().control(value)

    @property
    def now(self):
        return len(self.samples)

    def level(self, line, time):
        pulses = self.lines[line]
        while pulses and pulses[0][1] <= time:
            pulses.pop(0)
        return int(bool(pulses) and pulses[0][0] <= time)

    async def tick(self, count=1):
        for _ in range(count):
            time = self.now * NS
            self.dut.clk.value = 0
            self.dut.ui_in.value = self.bus
            uio = self.host_data | (self.level(0, time) << 6) | (self.level(1, time) << 7)
            self.dut.uio_in.value = uio
            await Timer(10, unit="ns")
            ena, rst_n = (int(getattr(self.dut, name).value) for name in ("ena", "rst_n"))
            expected = self.model.step(self.bus, uio, ena=bool(ena), rst_n=bool(rst_n))
            self.dut.clk.value = 1
            await Timer(10, unit="ns")
            uo, oe = int(self.dut.uo_out.value), int(self.dut.uio_oe.value)
            assert (uo, oe) == (expected.uo, expected.uio_oe), f"model differs at clock {self.now}"
            if oe & 15:
                assert (int(self.dut.uio_out.value) ^ expected.uio_out) & 15 == 0, "host read differs"
            self.samples.append(uo)

    async def engine(self, index, name, *, shift, execctrl, pinctrl=0):
        await select(self, index)
        await self.write_word(SHIFT, shift)
        await self.write_word(EXEC, execctrl)
        await self.write_word(PINCTRL, pinctrl)
        await self.load(PROGRAMS[name])

    async def transmitter(self):
        await self.reset()
        await self.write_word(OWNER, 3)
        await self.engine(1, "drive", shift=0x05, execctrl=0x20, pinctrl=0x1010)
        await self.write_word(PINS, 0)
        await self.engine(0, "encode", shift=0x0e, execctrl=0x3e1)
        await self.write_word(LINK_MODE, 1)

    async def receiver(self):
        await self.reset()
        await self.engine(1, "decode", shift=0x0d, execctrl=0x203e0)
        await self.engine(0, "sample", shift=0x02, execctrl=0x3e0)
        await self.write_word(ROUTE, 1 | 4 << 17)
        await self.write_word(LINK_MODE, 1)
        await self.write_word(GROUP, 3)
        await select(self, 1)

    async def transmit(self, data):
        """Send data as one continuous stream. Returns the levels of uo[1:0] from the
        first pulse on. Two words of ones follow, to push the data out of the encoder."""
        queue = e1.words(data) + [0xffffffff] * 2
        for word in queue[:4]:
            await self.write_word(TX, word)
        start = self.now
        await self.write_word(GROUP, 3)
        for word in queue[4:]:
            while await self.read(LEVEL) & 15 == 4:
                await self.tick(40)
            await self.write_word(TX, word)
        length = len(data) * 8 * BIT
        first = next((index for index in range(start, self.now) if self.samples[index] & 3), None)
        while first is None or self.now < first + length:
            await self.tick(100)
            first = first or next((index for index in range(start, self.now)
                                   if self.samples[index] & 3), None)
        await select(self, 1)
        assert await self.read(DEBUG) == 0 and not await self.read(STATUS) & 4
        return [sample & 3 for sample in self.samples[first:first + length]]

    def send(self, symbols, *, width=12 * NS, phase=0, rate=0, jitter=0):
        """Drive HDB3 symbols. jitter is the peak-to-peak error of each edge in ns.
        Returns the clock at which the last bit ends."""
        start = self.now + 8
        period = Fraction(BIT * NS) * (1 + Fraction(rate))
        for index, symbol in enumerate(symbols):
            if symbol:
                begin = start * NS + phase + index * period
                edges = [self.random.randint(0, jitter) - jitter // 2 for _ in range(2)]
                self.lines[symbol < 0].append((begin + edges[0], begin + width + edges[1]))
        return start + len(symbols) * BIT

    async def received(self, count, timeout=200000):
        """Collect count words from the decoder while the line keeps running."""
        result, deadline = [], self.now + timeout
        while len(result) < count:
            assert self.now < deadline, f"only {len(result)} of {count} words"
            if await self.read(LEVEL) >> 4:
                result.append(await self.read_word(RX))
            else:
                await self.tick(100)
        return result


def waveform(symbols):
    return [level for symbol in symbols
            for level in [{1: 1, -1: 2, 0: 0}[symbol]] * 12 + [0] * 12]


def observed(levels):
    """Symbols back from the pins, checking the pulse shape of every bit."""
    result = []
    for index in range(0, len(levels), BIT):
        chunk = levels[index:index + BIT]
        assert chunk[0] != 3 and chunk == [chunk[0]] * 12 + [0] * 12, index // BIT
        result.append({1: 1, 2: -1, 0: 0}[chunk[0]])
    return result


def check_line_rules(symbols):
    assert "0000" not in "".join(str(abs(symbol)) for symbol in symbols)
    last, violations = 0, []
    for symbol in symbols:
        if symbol:
            if symbol == last:
                violations.append(symbol)
            last = symbol
    assert all(a == -b for a, b in zip(violations, violations[1:])), "DC balance"
    assert abs(sum(symbols)) <= 2
    return len(violations)


def pack(bits):
    bits = bits + [0] * (-len(bits) % 8)
    return bytes(int("".join(map(str, bits[index:index + 8])), 2) for index in range(0, len(bits), 8))


def substitution_bits():
    """Zero runs of every length up to 12, at both parities, from a leading one."""
    bits = []
    for extra in range(2):
        for run in list(range(13)) + list(range(12, -1, -1)):
            bits += [1] * (1 + extra) + [0] * run + [1]
    bits += [1] * (-len(bits) % 32)
    return bits


def g704(count, seed):
    rng = random.Random(seed)
    return e1.frames([rng.randbytes(31) for _ in range(count)])


@cocotb.test()
async def e1_hex_files_and_sizes(dut):
    for name, words in PROGRAMS.items():
        text = (ROOT / "examples" / f"e1_{name}.hex").read_text()
        assert [int(line, 16) for line in text.split()] == words, name
        assert len(words) == SIZES[name]
    assert PROGRAMS["decode"][28] == assemble("out x, 2")[0]     # reached by MOV PC
    await Bench(dut).reset()


@cocotb.test()
async def e1_tx_substitutions_exact_waveform(dut):
    h = Bench(dut)
    await h.transmitter()
    data = pack(substitution_bits()) + bytes((0x80, 0, 0, 0)) + bytes(12) + b"\xff" * 4
    levels = await h.transmit(data)
    expected = e1.encode(e1.bits_of(data) + [1] * 8)[:len(data) * 8]
    assert levels == waveform(expected)
    symbols = observed(levels)
    assert check_line_rules(symbols) > 40
    groups = {tuple(symbols[index:index + 4]) for index in range(len(symbols) - 3)}
    assert {(0, 0, 0, 1), (0, 0, 0, -1), (1, 0, 0, 1), (-1, 0, 0, -1)} <= groups


@cocotb.test()
async def e1_tx_g704_frames_exact_waveform(dut):
    h = Bench(dut)
    await h.transmitter()
    data = g704(6, 704)
    levels = await h.transmit(data)
    assert levels == waveform(e1.encode(e1.bits_of(data) + [1] * 8)[:len(data) * 8])
    check_line_rules(observed(levels))


@cocotb.test()
async def e1_rx_widths_phases_and_rates(dut):
    h = Bench(dut)
    cases = [(10, 0, "0.00005"), (10, 7, "-0.00005"), (12, 13, "0.00005"),
             (12, 19, "-0.00005"), (15, 3, "0.00005"), (15, 17, "-0.00005")]
    data = g704(2, 823)
    for width, phase, rate in cases:
        await h.receiver()
        bits = e1.bits_of(data) + [1] * 256
        h.send(e1.encode(bits), width=width * NS, phase=phase, rate=rate)
        words = await h.received(len(data) // 4)
        assert e1.unwords(words) == data, (width, phase, rate)
        assert await h.read(IRQ) == 0, (width, phase, rate)
        h.lines = [[], []]


@cocotb.test()
async def e1_rx_jitter_and_zero_patterns(dut):
    h = Bench(dut)
    data = pack(substitution_bits()) + g704(2, 12)
    data += bytes(-len(data) % 4)
    for phase, rate in ((0, "0.00005"), (11, "-0.00005")):
        await h.receiver()
        bits = e1.bits_of(data) + [1] * 256
        h.send(e1.encode(bits), phase=phase, rate=rate, jitter=96)     # 0.2 UI
        words = await h.received(len(data) // 4)
        assert e1.unwords(words) == data, (phase, rate)
        assert await h.read(IRQ) == 0
        h.lines = [[], []]


@cocotb.test()
async def e1_rx_flags_bad_marks_and_lost_signal(dut):
    h = Bench(dut)

    async def run(symbols, expected, flags):
        await h.receiver()
        h.send(symbols + e1.encode([1] * 192, polarity=next(s for s in reversed(symbols) if s)))
        size = len(expected) // 32
        assert await h.received(size) == e1.words(pack(expected)), flags
        assert await h.read(IRQ) == flags
        await h.write(IRQ, flags)
        assert await h.read(IRQ) == 0
        h.lines = [[], []]

    ones = [1, -1] * 16
    # A repeated polarity with no zero, then with one zero. Each symbol is still one bit.
    for gap in (0, 1):
        symbols = ones + [1] + [0] * gap + [1] + [-1, 1] * 24
        expected = [int(bool(s)) for s in symbols]
        expected += [1] * (-len(expected) % 32)
        await run(symbols, expected, BAD_MARK)
    # Signal lost for 4, 5, 9 and 40 bit times after an ordinary mark.
    for gap in (4, 5, 9, 40):
        symbols = ones + [0] * gap + [1, -1] * 20
        expected = [int(bool(s)) for s in symbols]
        expected += [1] * (-len(expected) % 32)
        await run(symbols, expected, NO_SIGNAL)
    # Signal lost straight after a substitution.
    bits = [1] * 20 + [0] * 4
    symbols = e1.encode(bits) + [0] * 30
    last = next(s for s in reversed(symbols) if s)
    symbols += [-last, last] * 20
    expected = bits + [0] * 30 + [1] * 40
    expected += [1] * (-len(expected) % 32)
    await run(symbols, expected, NO_SIGNAL)


@cocotb.test()
async def e1_rx_overflow_is_reported_and_recovers(dut):
    h = Bench(dut)
    await h.receiver()
    h.send(e1.encode([1] * 32 * 16))          # nobody reads
    await h.tick(32 * 16 * BIT)
    await select(h, 0)
    assert await h.read(DEBUG) == 4 and not await h.read(STATUS) & 4
    await h.receiver()                         # reset and reload
    h.lines = [[], []]
    data = g704(1, 5)
    h.send(e1.encode(e1.bits_of(data) + [1] * 256))
    assert e1.unwords(await h.received(8)) == data


@cocotb.test()
async def e1_round_trip_frames_from_own_transmitter(dut):
    h = Bench(dut)
    await h.transmitter()
    data = g704(8, 1988)
    levels = await h.transmit(data + b"\xff" * 24)
    await h.receiver()
    start = h.now + 8
    for index, level in enumerate(levels):
        for line in (0, 1):
            if level >> line & 1:
                begin = (start + index) * NS
                if h.lines[line] and h.lines[line][-1][1] == begin:
                    h.lines[line][-1] = h.lines[line][-1][0], begin + NS
                else:
                    h.lines[line].append((begin, begin + NS))
    result = e1.unwords(await h.received(len(data) // 4))
    assert result == data
    assert [byte & 0x7f for byte in result[::64]] == [e1.FAS] * 4
    assert all(byte & 0x40 for byte in result[32::64])
    assert await h.read(IRQ) == 0
