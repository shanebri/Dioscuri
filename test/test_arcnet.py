"""ARCNET firmware at the package pins, usable with RTL and functional gates.

Every clock is also compared with the independent Python reference model.
Needs the 64-word IMEM build.
"""
from fractions import Fraction
import random

import cocotb
from cocotb.triggers import Timer

from test import (Host, ROOT, CTRL, DEBUG, EXEC, IRQ, LEVEL, PINCTRL, PINS, RX, SHIFT,
                  STATUS, TX, check_frames)
from test_dual_pio import GROUP, OWNER, select
import arcnet
from pio_reference import Chip
from pioasm import assemble

NS = 20
SYMBOL = 20                 # clocks
TTA, TBR, TRP = (600, 680), (780, 10000), 3880
PROGRAMS = {name: assemble((ROOT / "examples" / f"arcnet_{name}.asm").read_text(), imem64=True)
            for name in ("tx", "rx", "node")}


def symbols(frame):
    """Independent expansion of information bytes into SD and ISU symbols."""
    result = [1] * 6
    for byte in frame:
        result += [1, 1, 0] + [int(bit) for bit in reversed(f"{byte:08b}")]
    return result


def remainder(data):
    """FCS check by polynomial division, independent of tools/arcnet.py."""
    bits = [int(bit) for byte in data for bit in reversed(f"{byte:08b}")] + [0] * 16
    for index in range(len(bits) - 16):
        if bits[index]:
            for offset in (0, 1, 14, 16):
                bits[index + offset] ^= 1
    return bits[-16:]


def valid_fcs(frame):
    sent = [int(bit) for byte in frame[-2:] for bit in reversed(f"{byte:08b}")]
    return remainder(frame[:-2]) == sent


class Bench(Host):
    """Host bus plus a digital line. Pulses are (start, end) in ns on each receive input."""

    def __init__(self, dut):
        super().__init__(dut)
        self.model = Chip(imem_addr_w=6)
        self.lines = [[], []]
        self.bus = 0
        self.echo = []       # (output pair, receive input, delay ns, width ns)
        self.previous = 0xff
        self.random = random.Random(1999)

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
        return not (pulses and pulses[0][0] <= time)

    async def tick(self, count=1):
        for _ in range(count):
            time = self.now * NS
            self.inputs = self.level(0, time) | (self.level(1, time) << 1)
            ui = self.bus | (self.inputs << 6)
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
            fell = self.previous & ~uo
            for pair, line, delay, width in self.echo:
                if fell >> pair & 1:
                    self.lines[line].append((time + delay, time + delay + width))
            self.previous = uo
            self.samples.append(uo)

    async def reset(self):
        await super().reset()
        for engine in (0, 1):
            await select(self, engine)
            await self.write_word(PINS, 0xff)

    def send(self, line, frame, start=None, *, width=100, phase=0, rate=0, jitter=0, raw=None):
        """Drive one frame. Returns the clock at which its last symbol ends.

        jitter is the largest spacing error in ns between any two pulses.
        """
        start = self.now + 4 if start is None else start
        period = Fraction(400) * (1 + Fraction(rate))
        data = raw if raw is not None else symbols(frame)
        for index, bit in enumerate(data):
            if bit:
                begin = start * NS + phase + index * period + self.random.randint(0, jitter)
                self.lines[line].append((begin, begin + width))
        return start + len(data) * SYMBOL

    async def program(self, engine, name, *, transmit=0, receive=0, shift, execctrl=0x3e0):
        await select(self, engine)
        await self.write_word(PINCTRL, arcnet.pin_control(transmit, receive))
        await self.write_word(SHIFT, shift)
        await self.write_word(EXEC, execctrl)
        await self.load(PROGRAMS[name])

    async def transmitter(self, engine=0, transmit=0):
        await self.program(engine, "tx", transmit=transmit, shift=arcnet.TX_SHIFT)
        await self.write(CTRL, 1)

    async def receiver(self, engine=1, receive=1):
        await self.program(engine, "rx", receive=receive, shift=arcnet.RX_SHIFT)
        await self.write(CTRL, 1)
        await self.tick(320)

    async def node(self, engine, station, successor, *, launch=False):
        await self.program(engine, "node", transmit=2 * engine, receive=engine, shift=arcnet.NODE_SHIFT,
                           execctrl=arcnet.node_execctrl(arcnet.LAUNCH if launch else arcnet.ATTACH))
        await self.write_word(TX, arcnet.station_word(station, successor))

    async def feed(self, words, level_mask=15):
        for word in words:
            while await self.read(LEVEL) & level_mask == 4:
                pass
            await self.write_word(TX, word)

    async def receive(self, timeout=4000):
        """Read one frame from arcnet_rx on the selected engine."""
        result, deadline = [], self.now + timeout
        while True:
            assert self.now < deadline, f"no end of frame after {bytes(result).hex()}"
            if await self.read(LEVEL) >> 4:
                word = await self.read_word(RX)
                if word == arcnet.END:
                    return bytes(result)
                assert word < 256
                result.append(word)
                deadline = self.now + timeout


def decode(samples, pair, start=0):
    """Check exact pulse shapes on an output pair. Returns [(first clock, end clock, bytes)]."""
    levels = [sample >> pair & 3 for sample in samples]
    frames, cursor = [], start
    while True:
        while cursor < len(levels) and levels[cursor] == 3:
            cursor += 1
        if cursor == len(levels):
            return frames
        begin, received = cursor, []
        one, zero = [2] * 5 + [1] * 5 + [3] * 10, [3] * 20
        while True:
            chunk = levels[cursor:cursor + SYMBOL]
            if len(chunk) < SYMBOL:
                return frames            # still being sent
            assert chunk in (one, zero), f"bad symbol at clock {cursor}: {chunk}"
            if (len(received) - 6) % 11 == 0 and len(received) > 6 and chunk == zero:
                break
            received.append(int(chunk == one))
            cursor += SYMBOL
        assert received[:6] == [1] * 6
        body = received[6:]
        data = []
        for index in range(0, len(body), 11):
            assert body[index:index + 3] == [1, 1, 0]
            data.append(sum(bit << place for place, bit in enumerate(body[index + 3:index + 11])))
        assert received == symbols(data)
        frames.append((begin, cursor, bytes(data)))


SHORT = [arcnet.token(0x5a), arcnet.enquiry(0xff), bytes((arcnet.ACK,)), bytes((arcnet.NAK,)),
         arcnet.packet(0x21, 0x43, bytes((0, 0xff, 0x55, 0xaa, 0xfb, 4, 0x21, 0x21)))]
LONGEST = arcnet.packet(0x7e, 0x01, random.Random(878).randbytes(507))


@cocotb.test()
async def arcnet_hex_files_and_fixed_addresses(dut):
    for name, words in PROGRAMS.items():
        text = (ROOT / "examples" / f"arcnet_{name}.hex").read_text()
        assert [int(line, 16) for line in text.split()] == words, name
        assert len(words) <= (64 if name == "node" else 32)
    # Words carry these node addresses, so an edit must not move them.
    node = PROGRAMS["node"]
    expected = {0: "set y, 1 [1]", 3: "pull block", 5: "pull block", 13: "set x, 24",
                30: "pull block", 60: "set y, 0"}
    assert {address: node[address] for address in expected} == {
        address: assemble(source)[0] for address, source in expected.items()}
    await Bench(dut).reset()


@cocotb.test()
async def arcnet_tx_exact_waveforms(dut):
    h = Bench(dut)
    assert len(LONGEST) == 516 and all(valid_fcs(frame) for frame in (SHORT[-1], LONGEST))
    await h.reset()
    await h.transmitter()
    mark = h.now
    for frame in SHORT:
        await h.write(IRQ, 1)
        await h.feed(arcnet.transmit_words(frame))
        while not await h.read(IRQ) & 1:
            pass
    await h.tick(40)
    assert [frame for _, _, frame in decode(h.samples, 0, mark)] == SHORT
    assert await h.read(STATUS) & 4 == 0


@cocotb.test()
async def arcnet_tx_longest_packet(dut):
    h = Bench(dut)
    await h.reset()
    await h.transmitter()
    mark = h.now
    await h.feed(arcnet.transmit_words(LONGEST))
    while not await h.read(IRQ) & 1:
        pass
    await h.tick(40)
    (start, end, frame), = decode(h.samples, 0, mark)
    assert frame == LONGEST
    assert end - start == (6 + 11 * 516) * SYMBOL


@cocotb.test()
async def arcnet_rx_widths_phases_and_rates(dut):
    h = Bench(dut)
    await h.reset()
    await h.receiver()
    cases = [(width, phase, rate) for width in (100, 200) for phase in (0, 5, 13, 19)
             for rate in ("-0.0002", "0.0002")]   # both ends 0.01% out, in opposite directions
    for index, (width, phase, rate) in enumerate(cases):
        frame = SHORT[index % len(SHORT)]
        h.send(1, frame, width=width, phase=phase, rate=rate)
        assert await h.receive() == frame, (width, phase, rate)
        assert await h.read(IRQ) == 0
        await h.tick(300)
    assert await h.read(DEBUG) == 0


@cocotb.test()
async def arcnet_receivers_tolerate_jitter(dut):
    h = Bench(dut)
    await h.reset()
    station, successor = 0xa5, 0x5a
    await h.node(0, station, successor)
    await h.write(CTRL, 1)
    await h.receiver()
    mine = arcnet.token(station)
    # (pulse width, receiver jitter, node jitter) in ns; each has its own line.
    for width, limit, node_limit in ((100, 20, 20), (150, 50, 40), (200, 50, 40)):
        for trial in range(12):
            h.send(1, mine, width=width, phase=trial, jitter=limit)
            end = h.send(0, mine, width=width, phase=trial, jitter=node_limit)
            assert await h.receive() == mine, (width, trial)
            assert await h.read(IRQ) == 0
            await h.tick(end - h.now + 1720)
            await select(h, 0)
            assert await h.read(IRQ) == 1, (width, trial)
            await h.write(IRQ, 1)
            await select(h, 1)


@cocotb.test()
async def arcnet_rx_longest_packet(dut):
    h = Bench(dut)
    await h.reset()
    await h.receiver()
    h.send(1, LONGEST, phase=7, rate="0.0002")
    assert await h.receive() == LONGEST
    assert await h.read(IRQ) == 0 and await h.read(DEBUG) == 0


@cocotb.test()
async def arcnet_rx_rejects_malformed_frames_and_recovers(dut):
    h = Bench(dut)
    await h.reset()
    await h.receiver()
    good, clean = SHORT[0], symbols(SHORT[0])

    async def recovers():
        await h.tick(400)
        h.send(1, good)
        assert await h.receive() == good
        assert await h.read(IRQ) == 0
        await h.tick(300)

    for missing in range(1, 6):               # broken starting delimiter: nothing reported
        raw = clean[:]
        raw[missing] = 0
        end = h.send(1, None, raw=raw)
        await h.tick(end - h.now + 200)
        assert await h.read(LEVEL) == 0 and await h.read(IRQ) == 0, missing
        await recovers()
    second = 6 + 11                            # the second ISU's prefix
    missing_mark, late_mark = clean[:], clean[:]
    missing_mark[second] = 0
    late_mark.insert(second, 0)
    extra_mark = clean[:]
    extra_mark[second + 2] = 1
    trailing = clean + [0] * 7 + [1]           # not nine zeros after the last ISU
    for raw, count in ((missing_mark, 1), (late_mark, 1), (extra_mark, 1), (trailing, 3)):
        end = h.send(1, None, raw=raw)
        assert await h.receive() == good[:count]
        assert await h.read(IRQ) == arcnet.MALFORMED_IRQ
        await h.write(IRQ, arcnet.MALFORMED_IRQ)
        await h.tick(max(0, end - h.now))
        await recovers()

    end = h.send(1, SHORT[-1])                 # leave the FIFO full
    await h.tick(end - h.now + 400)
    assert await h.read(LEVEL) == 0x40 and await h.read(DEBUG) == 4
    assert [await h.read_word(RX) for _ in range(4)] == list(SHORT[-1][:4])
    await h.write(DEBUG, 4)
    await recovers()


@cocotb.test()
async def arcnet_two_nodes_pass_the_token_and_broadcast(dut):
    h = Bench(dut)
    await h.reset()
    await h.write_word(OWNER, 0xc)
    # One shared line: each receiver hears both transmitters, its own included.
    h.echo = [(pair, line, 130 + 40 * line, 150) for pair in (0, 2) for line in (0, 1)]
    a, b = 0x31, 0xe2
    await h.node(0, a, b, launch=True)
    await h.node(1, b, a)
    mark = h.now
    await h.write_word(GROUP, 3)
    rounds = 6
    await h.tick(rounds * 2 * 1500)            # no host access at all
    first, second = decode(h.samples, 0, mark), decode(h.samples, 2, mark)
    assert {frame for _, _, frame in first} == {arcnet.token(b)}
    assert {frame for _, _, frame in second} == {arcnet.token(a)}
    assert len(first) >= rounds and len(second) >= rounds
    merged = sorted([(*frame, 0) for frame in first] + [(*frame, 1) for frame in second])
    assert [item[3] for item in merged] == [index % 2 for index in range(len(merged))]
    gaps = [after[0] - before[1] for before, after in zip(merged, merged[1:])]
    dut._log.info("token turnaround %d..%d clocks over %d passes", min(gaps), max(gaps), len(gaps))
    assert TTA[0] <= min(gaps) and max(gaps) <= TTA[1]
    for engine in (0, 1):
        await select(h, engine)
        assert await h.read(IRQ) == 1 and await h.read(STATUS) & 5 == 1

    # Each node broadcasts once while the token keeps moving.
    mark = h.now
    sent = {}
    for engine, station in ((0, a), (1, b)):
        await select(h, engine)
        sent[engine] = arcnet.packet(station, arcnet.BROADCAST, bytes((engine, 0xff, 4, b, b, a, a)))
        await h.feed(arcnet.broadcast_words(sent[engine]))
    await h.tick(8000)
    # Skip a frame that was already on the line at the mark.
    while any(sample & 15 != 15 for sample in h.samples[mark:mark + 220]):
        mark += 1
    delays = []
    for engine, pair in ((0, 0), (1, 2)):
        frames = decode(h.samples, pair, mark)
        packets = [index for index, item in enumerate(frames) if item[2][0] == arcnet.PAC]
        assert len(packets) == 1 and frames[packets[0]][2] == sent[engine]
        assert valid_fcs(frames[packets[0]][2])
        after = frames[packets[0] + 1]
        assert after[2] == arcnet.token(b if engine == 0 else a)
        delays.append(after[0] - frames[packets[0]][1])
        assert len(frames) > packets[0] + 2    # the ring survived
    dut._log.info("broadcast to token delay %s clocks", delays)
    assert all(TBR[0] <= delay <= TBR[1] for delay in delays)


@cocotb.test()
async def arcnet_node_ignores_everything_but_its_token(dut):
    h = Bench(dut)
    await h.reset()
    station, successor = 0x9c, 0x05
    await h.node(0, station, successor)
    await h.write(CTRL, 1)
    await h.tick(400)
    mine = arcnet.token(station)
    decoy = bytes((0xff,)) + mine              # SD-like ones, then a token image
    clean = symbols(mine)
    broken = clean[:]
    broken[6 + 11 + 2] = 1
    others = [symbols(frame) for frame in (
        arcnet.token(station ^ 1), arcnet.token(successor), arcnet.token(station ^ 0x80),
        bytes((arcnet.ITT, station, station ^ 2)), bytes((arcnet.ITT, station ^ 2, station)),
        arcnet.enquiry(station), bytes((arcnet.ACK,)), mine + mine[:1],
        arcnet.packet(3, station, decoy + decoy + mine))] + [clean[1:], broken]
    for raw in others:
        mark = h.now
        end = h.send(0, None, raw=raw)
        await h.tick(end - h.now + 1000)
        assert all(sample & 3 == 3 for sample in h.samples[mark:]), raw
        assert await h.read(IRQ) == 0
        # The node must still take a real token afterwards.
        mark = h.now
        end = h.send(0, mine, phase=11)
        await h.tick(end - h.now + 1700)
        (start, _, frame), = decode(h.samples, 0, mark)
        assert frame == arcnet.token(successor)
        assert TTA[0] <= start - end <= TTA[1], start - end
        assert await h.read(IRQ) == 1
        await h.write(IRQ, 1)
        await h.tick(300)


@cocotb.test()
async def arcnet_station_completes_directed_packet_with_peer(dut):
    h = Bench(dut)
    await h.reset()
    station, peer = 0x12, 0x80
    await h.transmitter(engine=0, transmit=0)
    await h.receiver(engine=1, receive=1)
    outgoing = arcnet.packet(station, peer, b"Dioscuri on ARCNET")
    incoming = arcnet.packet(peer, station, bytes(range(40)))
    cursor = h.now

    async def reply(frame):
        """Host sends after TTA. Returns its position once the peer has decoded it."""
        nonlocal cursor, line_end
        await h.tick(max(0, line_end + TTA[0] - h.now))
        await select(h, 0)
        await h.write(IRQ, 1)
        await h.feed(arcnet.transmit_words(frame))
        while not await h.read(IRQ) & 1:
            pass
        await h.tick(40)
        (start, end, got), = decode(h.samples, 0, cursor)
        assert got == frame
        assert TTA[0] <= start - line_end < TRP, start - line_end
        cursor = h.now
        await select(h, 1)
        return end

    async def from_peer(frame, after=None):
        nonlocal line_end
        start = None if after is None else after + 640
        line_end = h.send(1, frame, start, width=120, phase=9)
        assert await h.receive() == frame
        assert await h.read(IRQ) == 0

    line_end = 0
    await select(h, 1)
    await from_peer(arcnet.token(station))
    end = await reply(arcnet.enquiry(peer))
    await from_peer(bytes((arcnet.ACK,)), end)
    end = await reply(outgoing)
    assert valid_fcs(outgoing)
    await from_peer(bytes((arcnet.ACK,)), end)
    end = await reply(arcnet.token(peer))
    # The peer now holds the token and does the same towards this station.
    await from_peer(arcnet.enquiry(station), end)
    end = await reply(bytes((arcnet.ACK,)))
    await from_peer(incoming, end)
    end = await reply(bytes((arcnet.ACK,)))
    await from_peer(arcnet.token(station), end)


@cocotb.test()
async def arcnet_node_runs_beside_uart(dut):
    h = Bench(dut)
    await h.reset()
    await h.write_word(OWNER, 1 << 4)
    station, successor = 0x44, 0x45
    await h.node(0, station, successor)
    await select(h, 1)
    await h.write_word(PINCTRL, 4 | (1 << 3) | (4 << 8) | (1 << 11))
    await h.write_word(SHIFT, 7)
    await h.write_word(EXEC, 0x3e0)
    await h.load((ROOT / "examples" / "uart_packed_stream.asm").read_text())
    payload = bytes(random.Random(5).randbytes(16))
    await h.write_word(TX, len(payload) - 1)
    for index in range(0, 12, 4):
        await h.write_word(TX, int.from_bytes(payload[index:index + 4], "little"))
    h.lines[0].clear()
    mark = h.now
    end = h.send(0, arcnet.token(station), h.now + 500)
    await h.write_word(GROUP, 3)
    await h.tick(100)
    await h.write_word(TX, int.from_bytes(payload[12:], "little"))
    await h.tick(end - h.now + 1700)
    (start, _, frame), = decode(h.samples, 0, mark)
    assert frame == arcnet.token(successor) and TTA[0] <= start - end <= TTA[1]
    check_frames([sample >> 4 & 1 for sample in h.samples[mark:]], payload, 14)
