"""Pin-only protocol checks. The runner enables cocotb registration explicitly."""

import json
import os
import re


def spi_program(converter, fixtures, phase=0):
    """Separate single-frame host contract. Keep all original PIO instructions.

    Eight bits, CPOL=0, normal input synchronizer, manual PULL IFEMPTY.
    Disabling speculative refill makes !OSRE test the same counter on both
    machines. The SDK's continuous-transfer configuration remains rejected.
    """
    name = f"spi_cpha{phase}_cs"
    profile = dict(
        entry=8 - phase,
        out_base=2,
        in_base=3,
        side_base=4,
        initial_dirs=52,
        initial_pins=32,
        push_threshold=8,
        pull_threshold=8,
        initial_x=6,
        initial_y=6,
        out_count=1,
        in_right=False,
        out_right=False,
        autopush=True,
        autopull=False,
        sm_hz=50_000_000,
    )
    source = (fixtures / "spi.pio").read_text()
    source = re.sub(r"%\s*c-sdk\s*\{.*?%\}", lambda m: "\n" * m[0].count("\n"), source, flags=re.S)
    return next(r for r in converter.convert(source, {name: profile}) if r.name == name)


class SpiSlave:
    """Drive MISO before edge t+k, in response to SCK observed after edge t."""

    tx = (0x93, 0x6A)
    rx = (0xAA, 0x55)

    def __init__(self, mode, divider, late):
        self.phase = mode & 1
        self.idle = self.clock = mode >> 1
        self.divider = divider
        self.response = 2 * divider - 2 + late
        self.late = late
        self.bits = [word >> bit & 1 for word in self.rx for bit in range(7, -1, -1)]
        self.miso = 0 if self.phase else self.bits[0]  # CPHA0 slave presents the first bit before enable.
        self.pending = {}
        self.samples = []

    def drive(self, t):
        self.miso = self.pending.pop(t, self.miso)
        return self.miso

    def observe(self, t, sck, mosi):
        if sck == self.clock:
            return
        self.clock = sck
        if (sck != self.idle) == bool(self.phase):
            if len(self.samples) < len(self.bits):
                self.pending[t + self.response] = self.bits[len(self.samples)]
        else:
            assert t == (4 * len(self.samples) + 2 + self.phase) * self.divider
            self.samples.append(mosi)

    def verify(self, words):
        assert self.samples == [w >> b & 1 for w in self.tx for b in range(7, -1, -1)]
        # With a one-clock miss the old bit survives through each sample.
        expected = (0x55 if self.phase else 0xD5, 0x2A) if self.late else self.rx
        assert tuple(words) == expected, (words, expected)
        assert (tuple(words) != self.rx) == bool(self.late)


if os.environ.get("PIO_CONVERT_RTL") == "1":
    import cocotb
    from cocotb.triggers import Timer
    from test import Host, ROOT, CTRL, TX, RX, VERSION, check_frames
    import pio_convert
    from pio_reference import Chip, START, RESUME

    FIXTURES = ROOT / "test/fixtures/pico_examples"
    SELECTORS = dict(
        X=0,
        Y=1,
        OSR=2,
        ISR=3,
        SHIFTCTRL=16,
        EXECCTRL=17,
        PINCTRL=18,
        DIVIDER=19,
        ROUTE=22,
        FILTER=25,
        PINS=4,
        OD=24,
        DIRS=23,
    )

    class Bench(Host):
        def __init__(self, dut):
            super().__init__(dut)
            self.model = Chip(imem_addr_w=6, link_capable=True)

        def control(self, value):
            self.bus = value
            super().control(value)

        async def tick(self, count=1):
            for _ in range(count):
                d = self.dut
                d.ui_in.value = self.bus | self.inputs << 6
                d.clk.value = 0
                await Timer(10, unit="ns")
                ui, uio, ena, rst = (int(getattr(d, s).value) for s in ("ui_in", "uio_in", "ena", "rst_n"))
                expected = self.model.step(ui, uio, ena=bool(ena), rst_n=bool(rst))
                d.clk.value = 1
                await Timer(10, unit="ns")
                uo, data, oe = (int(getattr(d, s).value) for s in ("uo_out", "uio_out", "uio_oe"))
                assert (uo, oe, data) == (expected.uo, expected.uio_oe, expected.uio_out), (
                    len(self.samples),
                    uo,
                    oe,
                    data,
                    expected,
                )
                self.samples.append(uo | ((data & oe & 240) << 4))

        async def program(self, name, data, divider=1, cpol=False, miso=None):
            await self.reset()
            assert await self.read(VERSION) == 0x22
            assert await self.read_word(31) == 1 << 31
            if name in ("spi_cpha0_cs", "spi_cpha1_cs"):
                result = spi_program(pio_convert, FIXTURES, int(name == "spi_cpha1_cs"))
                self.inputs = 1  # MISO held high
            else:
                stem = {
                    "hub75_row": "hub75",
                    "spi_cpha0": "spi",
                    "spi_cpha1": "spi",
                    "manchester_rx": "manchester_encoding",
                    "differential_manchester_tx": "differential_manchester",
                }.get(name, name)
                cfg = json.loads((FIXTURES / "config" / (stem + ".json")).read_text())
                cfg[name]["sm_hz"] = 50_000_000 / divider
                if stem == "spi":
                    cfg[name]["params"]["cpol"] = cpol
                results = pio_convert.convert((FIXTURES / (stem + ".pio")).read_text(), cfg)
                result = next(r for r in results if r.name == name)
            assert result.verdict in ("unchanged", "converted"), result.report
            self.mapping = result.report["pin_map"]
            if miso is not None:
                self.inputs = miso << self.mapping[3]["input"]
            await self.load(result.words, result.report["layout"]["origin"])
            regs = result.report["registers"]
            assert regs.keys() <= SELECTORS.keys() and regs["DIVIDER"] == divider
            for reg, selector in SELECTORS.items():
                if reg in regs:
                    await self.write_word(selector, regs[reg])
            for word in data:
                await self.write_word(TX, word)
            await self.write(CTRL, RESUME if {"X", "Y", "ISR", "OSR"} & regs.keys() else START)
            self.start = len(self.samples) - 1
            if result.report.get("startup", {}).get("kind") == "jmp":
                self.start += 1
            return result.report

        def pin(self, gpio):
            index = self.mapping[gpio]["output"]
            return [sample >> index & 1 for sample in self.samples[self.start :]]

    @cocotb.test()
    async def ws2812(dut):
        h = Bench(dut)
        words = [0x92C3A500, 0xE04F1800]
        await h.program("ws2812", words)
        await h.tick(500)
        line = h.pin(2)
        decoded = []
        for t in range(0, 480, 10):
            cell = line[t : t + 10]
            assert cell in ([0] * 4 + [1] * 6, [0] * 4 + [1] * 3 + [0] * 3), (t, cell)
            decoded.append(cell[-1])
        assert decoded == [w >> b & 1 for w in words for b in range(31, 7, -1)]
        assert not any(line[480:])

    @cocotb.test()
    async def uart_tx(dut):
        h = Bench(dut)
        payload = [0x53, 0xE1, 0x86]
        await h.program("uart_tx", payload)
        await h.tick(260)
        assert check_frames(h.pin(2), payload, 8) == [8, 88, 168]

    @cocotb.test()
    async def pwm(dut):
        h = Bench(dut)
        await h.program("pwm", [3, 11, 7])
        await h.tick(203)
        # Three setup ticks, then sixteen iterations of three ticks each.
        for start, compare in enumerate([3, 11, 7, 7]):
            rise = 4 + (15 - compare) * 3
            assert h.pin(2)[start * 51 : (start + 1) * 51] == [0] * rise + [1] * (51 - rise)

    async def check_spi(dut, phase):
        h = Bench(dut)
        data = [0x53, 0xD8, 0x26]
        await h.program(f"spi_cpha{phase}_cs", [b << 24 for b in data])
        await h.tick(120)
        mosi, clock, cs = h.pin(2), h.pin(4), h.pin(5)
        for frame, value in enumerate(data):
            t = 36 * frame
            assert cs[t : t + 36] == [1, 1] + [0] * 34
            assert clock[t : t + 36] == [0, 0] + [0, 0, 1, 1] * 8 + [0, 0]
            # CPHA0 changes data two ticks before the rising edge. CPHA1
            # changes there and samples two ticks later on the falling edge.
            start = t + 2 + 2 * phase
            bits = [(value >> b) & 1 for b in range(7, -1, -1)]
            assert mosi[start : start + 32] == [bit for bit in bits for _ in range(4)]
            assert sum(mosi[start + 2 + bit * 4] << (7 - bit) for bit in range(8)) == value
        assert all(cs[108:]) and not any(clock[108:])
        for _ in data:
            assert await h.read_word(RX) == 255

    @cocotb.test()
    async def spi_cpha0_cs(dut):
        await check_spi(dut, 0)

    @cocotb.test()
    async def spi_cpha1_cs(dut):
        await check_spi(dut, 1)

    @cocotb.test()
    async def hub75_row(dut):
        h = Bench(dut)
        rows = [(3, 0), (22, 1), (13, 1023), (31, 9)]
        await h.program("hub75_row", [(x << 5) | addr for addr, x in rows])
        await h.tick(sum(x + 17 for _, x in rows) + 10)
        latch, oe = h.pin(7), h.pin(8)
        address = list(zip(*(h.pin(i) for i in range(2, 7))))
        t = 0
        for row, x in rows:
            end = t + 17 + x
            assert latch[t:end] == [0] * 8 + [1] * 8 + [0] * (x + 1)
            assert oe[t:end] == [1] * 16 + [0] * (x + 1)
            assert all(sum(bit << i for i, bit in enumerate(bits)) == row for bits in address[t:end])
            t = end
        assert all(oe[t:]) and not any(latch[t:])

    async def timed_spi(dut, mode):
        for divider in (2, 5):
            for late in (False, True):
                slave = SpiSlave(mode, divider, late)
                h = Bench(dut)
                report = await h.program(
                    f"spi_cpha{slave.phase}",
                    [w << 24 for w in slave.tx],
                    divider,
                    bool(slave.idle),
                    slave.miso,
                )
                assert report["conditions"][-1]["limit_ns"] == (2 * divider - 2) * 20
                assert h.pin(4) == [slave.idle]
                for t in range(1, 64 * divider + 1):
                    h.inputs = slave.drive(t) << h.mapping[3]["input"]
                    await h.tick()
                    slave.observe(t, h.pin(4)[-1], h.pin(2)[-1])
                slave.verify([await h.read_word(RX) for _ in slave.tx])

    @cocotb.test()
    async def spi_mode0(dut):
        await timed_spi(dut, 0)

    @cocotb.test()
    async def spi_mode1(dut):
        await timed_spi(dut, 1)

    @cocotb.test()
    async def spi_mode2(dut):
        await timed_spi(dut, 2)

    @cocotb.test()
    async def spi_mode3(dut):
        await timed_spi(dut, 3)

    @cocotb.test()
    async def manchester_rx(dut):
        h = Bench(dut)
        await h.program("manchester_rx", [])
        await h.tick(17)
        data = [0xD31700A6, 0xD056B9F1]
        for word in data:
            for bit in range(32):
                value = word >> bit & 1
                for level in (1 - value, value):
                    h.inputs = level << h.mapping[2]["input"]
                    await h.tick(6)
        await h.tick(4)
        assert [await h.read_word(RX) for _ in data] == data

    @cocotb.test()
    async def differential_manchester_tx(dut):
        h = Bench(dut)
        data = [0x8AEF2731, 0xA62FD018]
        await h.program("differential_manchester_tx", data)
        await h.tick(1026)
        line = h.pin(2)
        assert line[:2] == [0, 0]  # PULL then OUT
        value = 0
        decoded = []
        for t in range(2, 1026, 16):
            first, second = line[t : t + 8], line[t + 8 : t + 16]
            assert first == [1 - value] * 8 and second == [second[0]] * 8
            decoded.append(int(first != second))
            value = second[0]
        assert decoded == [w >> b & 1 for w in data for b in range(32)]
