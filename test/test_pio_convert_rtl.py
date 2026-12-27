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
    profile = json.loads((fixtures / "config/spi.json").read_text())[name]
    profile.update(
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

        async def tick(self, count=1):
            for _ in range(count):
                d = self.dut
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

        async def program(self, name, data):
            await self.reset()
            assert await self.read(VERSION) == 0x22
            assert await self.read_word(31) == 1 << 31
            if name in ("spi_cpha0_cs", "spi_cpha1_cs"):
                result = spi_program(pio_convert, FIXTURES, int(name == "spi_cpha1_cs"))
                self.inputs = 1  # MISO held high
            else:
                stem = "hub75" if name == "hub75_row" else name
                cfg = json.loads((FIXTURES / "config" / (stem + ".json")).read_text())
                cfg[name]["sm_hz"] = 50_000_000  # synthetic one-clock SM ticks
                results = pio_convert.convert((FIXTURES / (stem + ".pio")).read_text(), cfg)
                result = next(r for r in results if r.name == name)
            assert result.verdict in ("unchanged", "converted"), result.report
            self.mapping = result.report["pin_map"]
            await self.load(result.words, result.report["layout"]["origin"])
            regs = result.report["registers"]
            assert regs.keys() <= SELECTORS.keys() and regs["DIVIDER"] == 1
            for reg, selector in SELECTORS.items():
                if reg in regs:
                    await self.write_word(selector, regs[reg])
            for word in data:
                await self.write_word(TX, word)
            await self.write(CTRL, RESUME if {"X", "Y", "ISR"} & regs.keys() else START)
            self.start = len(self.samples) - 1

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
