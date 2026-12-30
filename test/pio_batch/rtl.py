"""Run every program that "runs" on the chip's RTL, in lockstep with the model.

    python3 test/pio_batch/rtl.py SOURCES
    python3 test/pio_batch/rtl.py SOURCES --gates NETLIST PDK_ROOT

The second form runs the same bench on the released gate-level netlist (from
tools/timing/verify_imem64_release.py --extract-layout) with the IHP cell
models at the revision pinned in .github/workflows/gds.yaml.

Needs Icarus Verilog and cocotb. The firmware and registers come from the
converter. The bench compares every output pin with tools/pio_reference.py on
every clock, while random input levels arrive and the host keeps writing and
reading the FIFOs. verify.py separately compares that model with the RP2040
model, so this is the second half of the chain, not a protocol test.

The divider is forced to 1 so that each run reaches many instructions.
"""

import json
import os
from pathlib import Path
import random
import sys
import tempfile
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE), str(ROOT / "test"), str(ROOT / "tools")]
CLOCKS = 6000


def runnable(sources):
    import run

    manifest = json.loads((HERE / "manifest.json").read_text())
    for program in manifest["programs"]:
        number, name = program["id"], program["program"]
        path = Path(sources) / program["repo"] / program["file"]
        for mode in ("settings", "no_c"):
            if run.one(path, name, number, mode).verdict in run.RUNS:
                yield number, name, path, mode
                break


def firmware(number, name, path, mode):
    import run
    from config import CFG

    base = CFG[number]
    cfg = dict(base[1])
    if "sm_hz" in cfg:
        cfg["sm_hz"] = 50_000_000
    if number == 5:  # a short servo period, so the loop finishes
        cfg.update(initial_isr=20, initial_x=5)
    if number == 2:
        cfg.update(initial_x=5, initial_osr=5)
    CFG[number] = (base[0], cfg)
    try:
        return run.one(path, name, number, mode)
    finally:
        CFG[number] = base


if os.environ.get("PIO_BATCH_SOURCES"):
    import cocotb
    from cocotb.triggers import Timer
    from test import Host, CTRL, TX, RX
    from pio_reference import Chip, START, RESUME

    SELECTORS = dict(X=0, Y=1, OSR=2, ISR=3, PINS=4, SHIFTCTRL=16, EXECCTRL=17, PINCTRL=18,
                     DIVIDER=19, ROUTE=22, DIRS=23, OD=24, FILTER=25)

    class Bench(Host):
        def __init__(self, dut, rng):
            super().__init__(dut)
            self.model = Chip(imem_addr_w=6, link_capable=True)
            self.rng = rng
            self.noise = False
            self.hold = 0
            self.clocks = self.edges = 0
            self.last = None
            self.visited = set()

        def control(self, value):
            self.bus = value
            self.dut.ui_in.value = value | (self.inputs & 3) << 6

        async def tick(self, count=1):
            for _ in range(count):
                d = self.dut
                if self.noise:
                    if not self.hold:
                        self.inputs = self.rng.getrandbits(6)
                        self.hold = self.rng.choice((1, 2, 3, 5, 8, 13, 40))
                        self.control(self.bus)
                        # Dedicated inputs 2..5 share pads 8..11.
                        d.uio_in.value = (int(d.uio_in.value) & 0x0F) | ((self.inputs >> 2) << 4)
                    self.hold -= 1
                d.ui_in.value = self.bus | (self.inputs & 3) << 6
                d.clk.value = 0
                await Timer(10, unit="ns")
                ui, uio, ena, rst = (int(getattr(d, s).value) for s in ("ui_in", "uio_in", "ena", "rst_n"))
                expected = self.model.step(ui, uio, ena=bool(ena), rst_n=bool(rst))
                d.clk.value = 1
                await Timer(10, unit="ns")
                uo, data, oe = (int(getattr(d, s).value) for s in ("uo_out", "uio_out", "uio_oe"))
                assert (uo, oe, data) == (expected.uo, expected.uio_oe, expected.uio_out), (
                    self.clocks, uo, oe, data, expected)
                self.samples.append(uo)
                self.clocks += 1
                pins = uo | (data & oe & 0xF0) << 4
                self.edges += self.last is not None and pins != self.last
                self.last = pins
                engine = self.model.engines[0]
                if engine.running:
                    self.visited.add(engine.pc)

    @cocotb.test()
    async def batch(dut):
        sources = os.environ["PIO_BATCH_SOURCES"]
        rows = []
        for number, name, path, mode in runnable(sources):
            result = firmware(number, name, path, mode)
            assert result.verdict in ("unchanged", "converted"), (name, result.report)
            rng = random.Random(number)
            h = Bench(dut, rng)
            await h.reset()
            origin = result.report["layout"]["origin"]
            await h.load(result.words, origin)
            registers = result.report["registers"]
            for reg, selector in SELECTORS.items():
                if registers.get(reg) is not None:
                    await h.write_word(selector, registers[reg])
            word = lambda: rng.getrandbits(rng.choice((2, 3, 32)))
            queued = 0
            for _ in range(2):
                await h.write_word(TX, word())
                queued += 1
            preload = {"X", "Y", "ISR", "OSR"} & {k for k, v in registers.items() if v is not None}
            await h.write(CTRL, RESUME if preload else START)
            h.noise = True
            while h.clocks < CLOCKS:
                await h.tick(rng.choice((5, 20, 80)))
                choice = rng.random()
                if choice < 0.35 and len(h.model.engines[0].tx) < 4:
                    await h.write_word(TX, word())
                    queued += 1
                elif choice < 0.6 and h.model.engines[0].rx:
                    await h.read_word(RX)
            row = dict(id=number, program=name, clocks=h.clocks, pin_changes=h.edges,
                       reached=len(h.visited), words=len(result.words), tx_words=queued)
            dut._log.info("%s", row)
            rows.append(row)
        (HERE / os.environ["PIO_BATCH_RESULT"]).write_text(json.dumps(rows, indent=1) + "\n")
        dut._log.info("%d programs matched on every clock", len(rows))


def main(sources, gates=None, netlist=None, pdk=None, *, module="rtl"):
    from cocotb_tools.runner import get_runner

    build = Path(tempfile.mkdtemp(prefix="pio_batch_rtl."))
    print(f"RTL artifacts in {build}", flush=True)
    if gates:
        assert gates == "--gates"
        cells = Path(pdk) / "ihp-sg13cmos5l/libs.ref"
        files = [cells / "sg13cmos5l_stdcell/verilog/sg13cmos5l_udp.v",
                 cells / "sg13cmos5l_io/verilog/sg13cmos5l_io.v",
                 cells / "sg13cmos5l_stdcell/verilog/sg13cmos5l_stdcell.v",
                 Path(netlist)]
        defines = {"GL_TEST": 1, "FUNCTIONAL": 1, "SIM": 1}
    else:
        listed = (ROOT / "info.yaml").read_text().split("  source_files:\n", 1)[1]
        files = []
        for line in listed.splitlines():
            if not line.startswith("    - "):
                break
            files.append(ROOT / "src" / line.split('"')[1])
        defines = {"IMEM64_RTL": 1, "ENGINE_LINK_RTL": 1}
    runner = get_runner("icarus")
    runner.build(sources=[*(f.resolve() for f in files), ROOT / "test/tb.v"], hdl_toplevel="tb",
                 build_dir=build, build_args=["-Wno-timescale", f"-I{ROOT / 'src'}"],
                 timescale=("1ns", "1ps"), defines={"COCOTB_RUNNER": 1, **defines}, always=True)
    results = runner.test(hdl_toplevel="tb", test_module=module, test_dir=HERE, build_dir=build,
                          results_xml=build / "results.xml",
                          extra_env={"PIO_BATCH_SOURCES": str(Path(sources).resolve()),
                                     "PIO_IMEM_ADDR_W": "6",
                                     "PIO_BATCH_RESULT": "gate_check.json" if gates else "rtl_check.json",
                                     "PYTHONPATH": os.pathsep.join(sys.path)})
    report = ElementTree.parse(results)
    assert len(report.findall(".//testcase")) == 1
    assert not any(report.findall(".//" + tag) for tag in ("skipped", "failure", "error")), results
    print("gate-level check passed" if gates else "RTL check passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
