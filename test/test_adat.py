"""ADAT firmware at the package pins, usable with RTL and functional gates.

Every clock is also compared with the independent Python reference model.
Needs the engine link. One clock here stands for 20.35 ns of line time.
"""
from fractions import Fraction
import random

import cocotb

from test import (ROOT, CTRL, DEBUG, EXEC, LEVEL, PINCTRL, PINS, RX, SHIFT, STATUS, TX)
from test_dual_pio import GROUP, OWNER, select
import adat
import test_coax
from pio_reference import Chip
from pioasm import assemble

NS = 20
CELL = 4                    # clocks a bit
LINK_MODE = 0x1f
JITTER = 8                  # ns, a tenth of a bit
SIZES = {"frame": 22, "line": 5, "sample": 26, "deframe": 32}
PROGRAMS = {name: assemble((ROOT / "examples" / f"adat_{name}.asm").read_text(), imem64=True)
            for name in SIZES}


class Bench(test_coax.Bench):
    """test_coax.Bench drives one line on ui[6] and checks the model every clock."""

    def __init__(self, dut):
        super().__init__(dut)
        self.model = Chip(imem_addr_w=6, link_capable=True)
        self.random = random.Random(48000)

    async def engine(self, index, name, *, shift, execctrl, pinctrl=0):
        await select(self, index)
        await self.write_word(SHIFT, shift)
        await self.write_word(EXEC, execctrl)
        await self.write_word(PINCTRL, pinctrl)
        await self.load(PROGRAMS[name])

    async def transmitter(self):
        await self.reset()
        await self.write_word(OWNER, 1)
        await self.engine(1, "line", shift=0x04, execctrl=0x60, pinctrl=0x08)
        await self.write_word(PINS, 0)
        await self.engine(0, "frame", shift=0x0c, execctrl=0x2a0)
        await self.write_word(LINK_MODE, 1)

    async def receiver(self):
        await self.reset()
        self.edges.clear()
        self.driven = 0
        await self.engine(1, "deframe", shift=0x0c, execctrl=0x3e0)
        await self.engine(0, "sample", shift=0x08, execctrl=0x336)
        await self.write_word(LINK_MODE, 1)
        await self.write_word(GROUP, 3)
        await select(self, 1)

    async def transmit(self, frames):
        """Send frames back to back. Returns uo[0] from the first transition to the end
        of the last frame, which is bit 10 of the first frame onwards."""
        queue = [word for frame in frames for word in adat.transmit_words(frame)]
        for word in queue[:4]:
            await self.write_word(TX, word)
        start = self.now
        await self.write_word(GROUP, 3)
        for word in queue[4:]:
            while await self.read(LEVEL) & 15 == 4:
                await self.tick(20)
            await self.write_word(TX, word)
        first = None
        while first is None or self.now < first + len(frames) * 1024:
            await self.tick(100)
            first = next((index for index in range(start, self.now) if self.samples[index] & 1), None)
        for engine in (0, 1):
            await select(self, engine)
            assert await self.read(DEBUG) == 0 and not await self.read(STATUS) & 4
        length = (len(frames) * adat.FRAME_BITS - 10) * CELL
        return [sample & 1 for sample in self.samples[first:first + length]]

    def send(self, stream, *, phase=0, rate=0, jitter=0):
        """Drive NRZI bits. Returns the clock at which the last bit ends."""
        start = self.now + 8
        period = Fraction(CELL * NS) * (1 + Fraction(rate))
        level = self.driven
        for index, bit in enumerate(stream):
            if bit:
                level ^= 1
                offset = self.random.randint(-jitter, jitter)
                self.edges.append((start * NS + phase + index * period + offset, level))
        return start + len(stream) * CELL

    async def collect(self, end, settle=1500):
        """Words from the deframer until the line has been idle for a while."""
        result = []
        while True:
            if await self.read(LEVEL) >> 4:
                result.append(await self.read_word(RX))
            elif self.now >= end + settle:
                return result
            else:
                await self.tick(40)


def random_frames(seed, count):
    rng = random.Random(seed)
    return [(rng.randrange(16), [rng.randrange(1 << 24) for _ in range(8)]) for _ in range(count)]


CORNERS = [(0, [0] * 8), (15, [0xffffff] * 8), (5, [0, 0xffffff, 0x800000, 1, 0x555555,
                                                    0xaaaaaa, 0x0f0f0f, 0x000010])]


def stream(frames):
    return [bit for frame in frames for bit in adat.bits(frame)]


def words(frames):
    return [word for frame in frames for word in adat.received_words(frame)]


@cocotb.test()
async def adat_hex_files_and_sizes(dut):
    for name, program in PROGRAMS.items():
        text = (ROOT / "examples" / f"adat_{name}.hex").read_text()
        assert [int(line, 16) for line in text.split()] == program, name
        assert len(program) == SIZES[name] <= 32
    await Bench(dut).reset()


@cocotb.test()
async def adat_tx_exact_waveform(dut):
    h = Bench(dut)
    await h.transmitter()
    frames = CORNERS + random_frames(1, 9)
    observed = await h.transmit(frames)
    line = adat.levels(stream(frames))
    assert line[:10] == [0] * 10 and line[10] == 1
    expected = [level for level in line[10:] for _ in range(CELL)]
    wrong = next((i for i, (a, b) in enumerate(zip(observed, expected)) if a != b), None)
    assert observed == expected, f"line differs at clock {wrong}"


@cocotb.test()
async def adat_rx_phases_and_rates(dut):
    h = Bench(dut)
    cases = [(phase, rate) for phase in (0, 3, 7, 11, 13, 17, 19, 5)
             for rate in ("0.0001", "-0.0001")]
    for index, (phase, rate) in enumerate(cases):
        await h.receiver()
        frames = CORNERS + random_frames(10 + index, 3)
        end = h.send(stream(frames), phase=phase, rate=rate)
        assert await h.collect(end) == words(frames), (phase, rate)


@cocotb.test()
async def adat_rx_edge_jitter(dut):
    h = Bench(dut)
    await h.receiver()
    for index in range(4):
        frames = random_frames(40 + index, 16)
        end = h.send(stream(frames), phase=5 * index, jitter=JITTER,
                     rate="0.0001" if index % 2 else "-0.0001")
        assert await h.collect(end) == words(frames), index


@cocotb.test()
async def adat_rx_recovers_from_a_cut_line_and_a_slow_host(dut):
    h = Bench(dut)
    await h.receiver()
    first, after = random_frames(60, 2), random_frames(61, 3)
    for cut in (7, 13, 40, 133, 251):                 # the line stops inside a frame
        end = h.send(stream(first[:1]) + adat.bits(first[1])[:cut])
        got = await h.collect(end)
        whole = words(first)
        assert got == whole[:len(got)] and 9 <= len(got) < 18, cut
        end = h.send(stream(after), phase=cut % 20)
        assert await h.collect(end) == words(after), cut
    end = h.send(stream(random_frames(62, 4)))        # nobody reads
    await h.tick(end - h.now + 100)
    got = await h.collect(h.now)
    assert got[:9] == words(random_frames(62, 1))
    for _ in range(2):                                # first frame after it may be damaged
        frames = random_frames(63, 3)
        end = h.send(stream(frames))
        got = await h.collect(end)
    assert got == words(frames)


@cocotb.test()
async def adat_round_trip_from_own_transmitter(dut):
    h = Bench(dut)
    await h.transmitter()
    frames = CORNERS + random_frames(70, 5)
    observed = await h.transmit(frames)
    await h.receiver()
    end = h.now + 8 + 40 + len(observed)
    previous, start = 0, h.now + 8 + 40               # ten idle bits stand for the sync zeros
    for index, level in enumerate(observed):
        if level != previous:
            h.edges.append(((start + index) * NS, level))
            previous = level
    assert await h.collect(end) == words(frames)
