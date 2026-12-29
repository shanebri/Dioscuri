"""PIO source compatibility, diagnostics, pin constraints and artifact checks."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import pioasm, pio_convert as cv

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "test/fixtures/pico_examples"


def convert(body, **config):
    (result,) = cv.convert(".program unit\n" + body, {"unit": config})
    return result


def codes(result):
    return {reason["code"] for reason in result.report["reasons"]}


class FrontEnd(unittest.TestCase):
    def test_all_golden(self):
        files = sorted(FIXTURES.glob("*.pio"))
        self.assertEqual(len(files), 26)
        count = 0
        for path in files:
            with self.subTest(file=path.name):
                golden = json.loads((FIXTURES / "golden" / (path.stem + ".json")).read_text())
                got = cv.parse(path.read_text())
                self.assertEqual(got, golden)
                count += len(got["programs"])
        self.assertEqual(count, 36)

    def test_expressions_symbols_and_directives(self):
        parsed = cv.parse("""/* comment */ .pio_version rp2040
.define public wide (2 * 3 | 4) // bitwise binds above multiply
.define public mask ((::1) >> 31)
.program a
.origin 4
.in 32 left auto 8
.out 3 right manual 12
.set 2
.fifo rx
.clock_div 2.25
.mov_status rxfifo < 3
.lang_opt python init = "hello; world"
.define *value (forward + 0b10)
.define forward 0x5
.side_set 1 optional pindirs
*entry: wait gpio, 17 [1] side 1
jmp !x, last
.word (0xa000 | 0x42)
public last: set x, value [(-5 / 2) + 3]
% python {
# do not strip // embedded comments
%}
.program b
.define value 2
mov x, !y
jmp x != y, 0
""")
        self.assertEqual(parsed["publicSymbols"], {"wide": 14, "mask": -1})
        a, b = parsed["programs"]
        self.assertEqual(a["publicSymbols"], {"value": 7})
        self.assertEqual(a["publicLabels"], {"entry": 0, "last": 3})
        self.assertEqual(a["usedGPIORanges"], 2)
        self.assertEqual(a["in"], dict(pinCount=32, right=False, autopush=True, threshold=8))
        self.assertEqual(a["out"], dict(pinCount=3, right=True, autopull=False, threshold=12))
        self.assertEqual(a["movStatus"], dict(type="STATUS_RX_LESSTHAN", n=3))
        self.assertEqual(a["fifoConfig"], "PIO_FIFO_JOIN_RX")
        self.assertEqual(a["clockDiv"], {"int": 2, "frac": 64})
        self.assertEqual(a["langOpts"][0]["value"], '"hello; world"')
        self.assertEqual(a["sideset"], dict(size=2, optional=True, pindirs=True))
        self.assertEqual([i["hex"] for i in a["instructions"]], ["3991", "0023", "A042", "E127"])
        self.assertEqual([i["hex"] for i in b["instructions"]], ["A02A", "00A0"])
        self.assertEqual(b["origin"], -1)
        self.assertIsNone(b["sideset"])

    def test_isolation_and_version(self):
        bad, good = cv.convert(".program bad\n.pio_version 1\nwait jmppin\n.program good\nnop")
        self.assertEqual(codes(bad), {"rp2350"})
        self.assertEqual(good.verdict, "unchanged")
        for feature in (
            ".pio_version rp2350\nnop",
            "mov pindirs, x",
            "irq next 1",
            "wait irq prev 2",
            "mov rxfifo[y], isr",
            ".fifo txput\nnop",
            ".in 4\nnop",
            ".mov_status irq set 1\nnop",
        ):
            with self.subTest(feature=feature):
                self.assertIn("rp2350", codes(convert(feature)))

    def test_invalid_source_never_emits(self):
        cases = (
            "nop [32]",
            "jmp unknown",
            "set x, 32",
            ".side_set 1\nnop",
            ".define a b\n.define b a\nnop",
            "set x, (1 / 0)",
            ".unknown 1",
            "in x, 0",
            "mov x, ::",
            "pull iffull",
            ".word 65536",
            "out null, 33",
            ".wrap\nnop",
            "nop\n.wrap_target",
            ".side_set 1 opt\nnop side 2",
            "loop: nop\nloop: nop",
            "nop\n.wrap\n.wrap",
        )
        for bad in cases:
            with self.subTest(source=bad):
                result = convert(bad)
                self.assertEqual(result.verdict, "needs_edits")
                self.assertTrue(codes(result) & {"syntax", "boundary"})
                self.assertIsNone(result.words)

    def test_sdk_merge_and_dynamic_arguments(self):
        src = """.out 2 right auto 16
.set 1
out pins, 1
% c-sdk {
void init(PIO pio, uint pin) {
    pio_sm_config c = unit_program_get_default_config(offset);
    // sm_config_set_out_pins(&c, 8, 3);
    sm_config_set_out_pins(&c, pin, 1);
    sm_config_set_out_shift(
        &c, false, /* dynamic */ auto_pull, 8);
    sm_config_set_clkdiv(&c, runtime_div);
    pio_sm_init(pio, sm, offset, &c);
}
%}"""
        result = convert(src)
        self.assertEqual(set(result.report["missing"]), {"out_base", "autopull", "sm_hz"})
        self.assertEqual(result.report["config"]["out_count"], 1)
        self.assertIsNone(result.report["rate"])
        self.assertIsNone(result.words)
        result = convert(src, out_base=3, initial_dirs=8, autopull=False, sm_hz=2_000_000)
        self.assertEqual(result.report["configuration"], "complete")
        self.assertEqual(result.report["registers"]["SHIFTCTRL"], 130)
        self.assertEqual(result.report["registers"]["DIVIDER"], 25)
        self.assertEqual(result.verdict, "unchanged")

    def test_sdk_constant_initial_state_and_lines(self):
        src = """set pins, 1
% c-sdk {
sm_config_set_set_pins(&cfg, 9u, 1);
pio_sm_set_consecutive_pindirs(pio, sm, 9, 1, true);
pio_sm_set_pins_with_mask(pio, sm, 512, 512);
sm_config_set_clkdiv(&cfg, 2.5f);
%}"""
        result = convert(src, clk_sys_hz=125000000)
        self.assertEqual(result.verdict, "unchanged")
        self.assertTrue(result.report["registers"]["PINS"] & 1)
        self.assertEqual(result.report["registers"]["DIVIDER"], 1)
        bad = convert(src.replace("2.5f", "unresolved").replace("%}", "\npio_sm_exec(pio, sm, 0);\n%}"))
        self.assertIn("sdk", codes(bad))
        self.assertEqual(bad.report["reasons"][0]["line"], 9)
        self.assertEqual(bad.report["missing"], ["sm_hz"])

    def test_shared_sdk_and_host_diagnostics(self):
        for result in cv.convert_file(FIXTURES / "spi.pio"):
            if result.name.endswith("_cs"):
                self.assertIn("osr_observer", codes(result))
                self.assertEqual(result.verdict, "needs_edits")
            else:
                self.assertEqual(result.verdict, "unchanged")
                self.assertEqual(result.report["conditions"][-1]["N"], 2)
            self.assertEqual(result.report["config"]["push_threshold"], 8)
        for result in cv.convert((FIXTURES / "spi.pio").read_text()):
            self.assertIn("push_threshold", result.report["missing"])
        i2c, _ = cv.convert_file(FIXTURES / "i2c.pio")
        self.assertTrue({"exec_data", "sdk", "resolved"} <= codes(i2c))
        self.assertEqual(i2c.report["config"]["entry"], 12)
        self.assertTrue(all(r["line"] > 0 for r in i2c.report["reasons"]))

    def test_sdk_setup_requires_a_constant_before_enable(self):
        setup = """nop
% c-sdk {
pio_sm_init(pio, sm, 0, &c);
pio_sm_exec(pio, sm, pio_encode_set(pio_x, 3));
pio_sm_set_enabled(pio, sm, true);
%}"""
        for bad in (
            setup.replace("pio_x, 3", "pio_x, runtime"),
            setup.replace("pio_x, 3", "pio_x, 32"),
            setup.replace("pio_sm_exec", "if (mode) pio_sm_exec"),
            setup.replace("pio_sm_exec", "pio_sm_set_enabled(pio, sm, true);\npio_sm_exec"),
            setup.replace("pio_sm_exec(pio, sm", "pio_sm_exec(pio, other"),
        ):
            with self.subTest(bad=bad):
                self.assertIn("sdk", codes(convert(bad)))
        pull = setup.replace("pio_encode_set(pio_x, 3)", "pio_encode_pull(false,true)")
        self.assertEqual(convert(pull).report["startup"]["kind"], "pull")
        self.assertIn("startup", codes(convert(pull.replace("false,true", "false,false"))))
        self.assertEqual(convert(setup).report["registers"]["X"], 3)
        self.assertEqual(convert(setup, initial_x=1).report["registers"]["X"], 1)
        need_pins = setup.replace("pio_x, 3", "pio_pindirs, 0")
        self.assertIn("set_base", convert(need_pins).report["missing"])
        released = convert(need_pins, set_base=3, set_count=1)
        self.assertEqual(released.verdict, "unchanged")
        self.assertGreaterEqual(released.report["pin_map"][3]["output"], 8)
        mandatory = setup.replace("nop", ".side_set 1\nnop side 1").replace(
            "pio_sm_init", "pio_sm_set_pins_with_mask(pio, sm, 4, 4);\npio_sm_init"
        )
        result = convert(mandatory, side_base=2, initial_dirs=4)
        self.assertEqual(result.report["config"]["initial_pins"], 0)

    def test_conditional_sdk_literals_are_unknown(self):
        result = convert(
            """out x, 1
% c-sdk {
if (mode) { sm_config_set_out_shift(&c, false, true, 8); }
sm_config_set_clkdiv_int_frac(&c, 2, 128);
%}""",
            clk_sys_hz=100000000,
        )
        self.assertEqual(set(result.report["missing"]), {"autopull", "out_right", "pull_threshold"})
        self.assertEqual(result.report["rate"]["requested_hz"], 40000000)
        self.assertIsNone(result.report["registers"]["SHIFTCTRL"])
        self.assertIsNone(result.words)


class Conversion(unittest.TestCase):
    def test_negative_reasons(self):
        # (reason, source, override) with one or more reasons per program.
        cases = [
            ("reserved", ".word 0xc080", {}),
            ("side_width", ".side_set 2\nnop side 2", {}),
            ("source_size", "nop\n" * 33, {}),
            ("config", "nop", dict(unknown=1)),
            ("boundary", "nop", dict(entry=1)),
            ("cross_sm", "irq 6", dict(irq_roles={"6": "cross_sm"})),
            ("target", "jmp 7", {}),
            ("target", "jmp 1\n.wrap\nnop", {}),
            ("pc_range", "out pc, 6", {}),
            ("pc_range", "mov pc, osr", {}),
            ("status", "mov x, status", {}),
            ("exec_data", "out exec, 16 [7]", {}),
            ("pc_layout", ".side_set 1\nmov pc, null side 0 [15]", {}),
            ("pc_layout", ".side_set 1\nmov exec, x side 0\nnop side 1 [10]", {}),
            ("origin", ".origin 1\n.side_set 1\nnop side 0 [9]", {}),
            ("address", ".side_set 1\nhere: set x, here side 0 [11]", {}),
            ("jmp_pin", ".side_set 1\njmp pin, 0 side 1 [15]", {}),
            ("page", ".side_set 1\n" + "nop side 1 [15]\n" * 16 + "jmp 0 side 0", {}),
            ("missing", "set pins, 1", {}),
            ("osr_overwrite", "mov osr, y", dict(autopull=True)),
            ("osr_overwrite", "pull\nout x, 32\nmov osr, x", dict(autopull=True)),
            ("nonblocking", "pull\npull noblock", dict(autopull=True)),
            ("nonblocking", "pull ifempty noblock", dict(autopull=True)),
            ("nonblocking", "out x, 1\npush noblock", dict(autopull=True)),
            ("nonblocking", ".fifo tx\npull noblock", {}),
            ("nonblocking", ".fifo rx\npush noblock", {}),
            ("osr_observer", "mov x, osr", dict(autopull=True)),
            ("osr_observer", "in osr, 1", dict(autopull=True)),
            ("osr_observer", "jmp !osre, 0", dict(autopull=True)),
            ("fifo_join", ".fifo rx\npull", {}),
            ("fifo_join", ".fifo tx\npush", {}),
            ("fifo_join", ".fifo rx\nout x, 1", dict(autopull=True)),
            ("fifo_join", ".fifo tx\nin x, 32", dict(autopush=True)),
            ("preload", ".origin 1\nnop", dict(initial_isr=1)),
            ("sync", "wait gpio 0", dict(sync_bypass=True)),
            ("clock_limit", "nop", dict(sm_hz=50000001)),
            ("rate", "nop", dict(sm_hz=3000000, tolerance_ppm=5000)),
            ("zero_window", "out pins, 5", dict(out_base=1, out_count=0)),
            ("wrap_gpio", "out pins, 4", dict(out_base=29, out_count=4)),
            ("wrap_gpio", "wait 1 pin 3", dict(in_base=29)),
            ("input_width", "mov x, pins", dict(in_base=4)),
            ("input_width", "in pins, 32", {}),
            ("output_width", "out pins, 1", dict(out_base=0, out_count=13)),
            ("capacity", "out pindirs, 5", dict(out_base=0, out_count=5)),
            ("capacity", "".join(f"wait gpio {i}\n" for i in range(7)), {}),
            ("undriven", "set pins, 1", dict(set_base=2, set_count=1)),
            ("extra_drive", "nop", dict(initial_dirs=1)),
            ("od", "nop", dict(open_drain=1)),
            ("routing", "out pins, 5\nin pins, 1", dict(out_count=5, out_base=0, initial_dirs=31, in_base=0)),
        ]
        for code, source, cfg in cases:
            with self.subTest(code=code, source=source):
                result = convert(source, **cfg)
                self.assertIn(code, codes(result))
                self.assertIn(result.verdict, ("needs_edits", "cannot_run"))
                self.assertIsNone(result.words)
                self.assertIsNone(result.asm)

    def test_illegal_raw_selectors(self):
        for word in (
            0x2060,
            0x2048,
            0x4080,
            0x40A0,
            0x8001,
            0xA060,
            0xA018,
            0xA004,
            0xC008,
            0xC068,
            0xC080,
            0xE060,
            0xE0E0,
        ):
            with self.subTest(word=hex(word)):
                self.assertIn("reserved", codes(convert(f".word {word}")))

    def test_invalid_words_do_not_hide_other_reasons(self):
        (result,) = cv.convert(".program test\n.word 0xc080\nmov x, status\nout exec, 16", force=True)
        self.assertIsNone(result.words)
        self.assertEqual(
            [(r["line"], r["code"]) for r in result.report["reasons"]],
            [(2, "reserved"), (3, "status"), (4, "exec_data")],
        )
        invalid = convert("foo 1\nnop [32]")
        self.assertEqual([r["line"] for r in invalid.report["reasons"]], [2, 3])

    def test_translate_word(self):
        side = dict(size=1, optional=False, pindirs=False)
        self.assertEqual(cv.translate_word(0xB782, side), 0xB882)
        self.assertEqual(cv.translate_word(0x77F0, side), 0x78F0)
        self.assertEqual(cv.translate_word(0xC017, sm=2), 0xC005)
        self.assertEqual(cv.translate_word(0xC060), 0xC040)
        self.assertEqual(cv.translate_word(0x20D7, sm=2), 0x20C5)
        self.assertEqual(cv.translate_word(0x20A2, gpio_map={18: 4}, in_base=16), 0x2084)
        self.assertEqual(cv.translate_word(0x0043, pc_map={3: 39}, pc=33), 0x0047)
        for word, opts in [
            (0xC080, {}),
            (0x0001, {}),
            (0xA005, {}),
            (0x20A0, {}),
            (0x0001, dict(pc_map={1: 32})),
            (0xAF42, dict(sideset=side)),
            (0xC010, {}),
            (0x2080, dict(gpio_map={0: 7})),
        ]:
            with self.subTest(word=hex(word)), self.assertRaises(ValueError):
                cv.translate_word(word, **opts)

    def test_irq_roles_and_relative_default(self):
        local = convert("irq 3\nwait 1 irq 3")
        self.assertEqual([x["role"] for x in local.report["interrupts"]], ["local", "local"])
        self.assertEqual(local.report["conditions"], [])
        host = convert("wait 1 irq 4", irq_roles={"4": "host"})
        self.assertEqual(host.verdict, "unchanged")
        self.assertEqual(host.report["interrupts"], [dict(line=2, flag=4, role="host")])
        for source in (
            "wait 1 irq 0 rel",
            "wait 0 irq 1",
            "irq wait 1",
            "irq 1",
            "jmp !x, check\nirq 2\ncheck: wait 1 irq 2",
            "irq 1\njmp 1",
        ):
            with self.subTest(source=source):
                result = convert(source)
                self.assertEqual(result.verdict, "converted" if "rel" in source else "unchanged")
                self.assertEqual(result.report["conditions"][0]["code"], "irq_service")
                self.assertTrue(all(i["role"] == "host" for i in result.report["interrupts"]))
        default = convert("irq 5 rel")
        self.assertEqual(default.report["config"]["sm"], 0)
        self.assertEqual(default.report["interrupts"], [dict(line=2, flag=5, role="host")])
        self.assertEqual(default.report["missing"], ["sm_hz"])
        self.assertIn("IRQ 5", default.report["conditions"][0]["message"])
        self.assertTrue(any("IRQ 5" in item for item in default.report["setup"]))
        self.assertEqual(convert("irq 7 rel", sm=2).report["interrupts"][0]["flag"], 5)

    def test_cross_program_irq_precedes_host_role(self):
        source = ".program a\nirq 2\n.program b\nwait 1 irq 2\n.program c\nirq 6"
        for first, second in (
            ("irq 2", "wait 1 irq 2"),
            ("irq 2", "wait 1 irq 1 rel"),
            ("irq 3 rel", "wait 1 irq 2"),
            (".word 0xc002", "irq clear 2"),
        ):
            a, b, c = cv.convert(
                source.replace("irq 2\n.program", first + "\n.program", 1).replace("wait 1 irq 2", second),
                {"a": {"irq_roles": {"2": "host"}}},
            )
            for result in (a, b):
                self.assertEqual(result.verdict, "needs_edits")
                self.assertIn("cross_sm", codes(result))
                self.assertEqual(result.report["interrupts"][0]["role"], "cross_sm")
                self.assertFalse(result.report["conditions"])
            self.assertEqual(c.report["conditions"][0]["code"], "irq_service")
        a, b, _ = cv.convert(source.replace("wait 1 irq 2", "wait 1 irq 2 rel"), {"b": {"sm": 1}})
        self.assertEqual([x.verdict for x in (a, b)], ["unchanged", "converted"])
        self.assertEqual(convert("irq 6", irq_roles={"6": "cross_sm"}).verdict, "needs_edits")

    def test_service_and_barrier_analysis(self):
        for body, cfg, condition in (
            ("out x, 1", dict(autopull=True), "tx_service"),
            ("pull\nout x, 32", dict(autopull=True), "tx_service"),
            (".fifo tx\npull", {}, "tx_service"),
            (".fifo rx\npush", {}, "rx_service"),
        ):
            result = convert(body, **cfg)
            self.assertIn(result.verdict, ("unchanged", "converted"))
            (item,) = result.report["conditions"]
            self.assertEqual(set(item), {"code", "line", "message"})
            self.assertEqual(item["code"], condition)
            self.assertGreater(item["line"], 1)
        result = convert("pull\nout x, 32\npull", autopull=True)
        self.assertFalse(result.report["manual_barriers"])
        self.assertIn("barrier", codes(result))
        self.assertEqual(result.words, [0x80E0, 0x6020, 0x80E0])
        self.assertTrue(result.report["registers"]["SHIFTCTRL"] & 4)
        exact = convert("pull\nout x, 1\nmov osr, y", autopull=True)
        self.assertTrue(exact.report["manual_barriers"])
        self.assertEqual(exact.report["conditions"], [])
        self.assertFalse(exact.report["registers"]["SHIFTCTRL"] & 4)
        # Same MOV with two predecessors, only one of which reaches threshold.
        branch = "pull\njmp !x skip\nout y, 7\nskip: out x, 1\nmov osr, y"
        self.assertIn("osr_overwrite", codes(convert(branch, autopull=True, pull_threshold=8)))
        self.assertEqual(convert(branch, autopull=True, pull_threshold=9).verdict, "converted")
        loop = "pull\nagain: out x, 1\njmp x-- again\nmov osr, y"
        self.assertIn("osr_overwrite", codes(convert(loop, autopull=True)))
        safe = convert("out x, 32\npull\nmov osr, y", autopull=True)
        self.assertEqual(safe.verdict, "converted")
        self.assertEqual(safe.report["conditions"][0]["code"], "tx_service")

    def test_input_width_is_reviewable(self):
        for read in ("mov x, pins", "in pins, 32", "in pins, 7"):
            result = convert(read, in_base=2)
            self.assertEqual(result.verdict, "needs_edits")
            self.assertEqual(codes(result), {"input_width"})

    def test_pin_allocation_and_delays(self):
        result = convert(
            ".side_set 1 opt\nout pins, 2 side 1 [7]\nset pins, 0\nin pins, 2\nwait gpio 22",
            out_base=7,
            out_count=2,
            set_base=8,
            set_count=2,
            side_base=7,
            initial_dirs=0x380,
            in_base=8,
        )
        self.assertEqual(result.verdict, "unchanged")
        ports = result.report["pin_map"]
        self.assertEqual(ports[7]["output"] + 2, ports[9]["output"])
        for pin in (8, 9):
            self.assertEqual(ports[pin]["output"], ports[pin]["input"] + 6)
        self.assertEqual(result.words[0], 0x7F02)
        self.assertIn(".sideset", result.asm)
        self.assertEqual(convert("nop [31]").words, [0xBF42])
        self.assertEqual(convert("out pc, 1\njmp 0").verdict, "unchanged")

    def test_rate_and_config(self):
        result = convert("nop", sm_hz=35000000, tolerance_ppm=300000)
        self.assertEqual(result.report["rate"]["divider"], 2)  # closest rate, not rounded ratio
        self.assertAlmostEqual(result.report["rate"]["error_ppm"], -2_000_000 / 7)
        self.assertEqual(result.verdict, "unchanged")
        self.assertEqual(convert("nop", sm_hz=1).report["rate"]["divider"], 65535)
        self.assertEqual(convert(".clock_div 2.5\nnop", clk_sys_hz=125000000).report["rate"]["divider"], 1)
        for cfg in (
            dict(autopull=1),
            dict(sm=4),
            dict(sm_hz=0),
            dict(clkdiv=None),
            dict(tolerance_ppm=-1),
            dict(fifo_join="bad"),
            dict(irq_roles={"8": "host"}),
            dict(initial_dirs=-1),
        ):
            with self.subTest(cfg=cfg):
                self.assertEqual(codes(convert("nop", **cfg)), {"config"})

    def test_artifacts_and_cli(self):
        output = ROOT / "test/output"
        output.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as folder:
            run = Path(folder)
            paths = sorted(FIXTURES.glob("*.pio"))
            ran = subprocess.run(
                [sys.executable, str(ROOT / "tools/pio_convert.py"), *paths, "--summary", "-o", run],
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(len(ran.stdout.splitlines()), 36)
            rows = {row.split()[0]: row for row in ran.stdout.splitlines()}
            self.assertTrue(rows["uart_rx"].endswith("[if rx_service, irq_service]"))
            self.assertIn("[if tx_service]", rows["ws2812"])
            self.assertNotIn("[if ", rows["addition"])
            self.assertEqual(len(list(run.glob("*/*.json"))), 36)
            for path in paths:
                for result in cv.convert_file(path):
                    base = run / path.stem / result.name
                    report = json.loads(base.with_suffix(".json").read_text())
                    self.assertEqual(report["verdict"], result.verdict)
                    self.assertEqual(report["conditions"], result.report["conditions"])
                    if result.verdict in ("unchanged", "converted"):
                        asm = base.with_suffix(".asm").read_text()
                        self.assertEqual(
                            pioasm.assemble(asm, imem64=True, origin=report["layout"]["origin"]), result.words
                        )
                        self.assertEqual(
                            [int(w, 16) for w in base.with_suffix(".hex").read_text().split()], result.words
                        )
                    else:
                        self.assertFalse(base.with_suffix(".asm").exists())
                        self.assertFalse(base.with_suffix(".hex").exists())
            (forced,) = cv.convert(".program test\nmov x, status", force=True)
            forced.write(run)
            self.assertTrue((run / "test.forced.asm").read_text().startswith("; FORCED"))
            self.assertTrue(json.loads((run / "test.forced.json").read_text())["forced"])
            self.assertTrue((run / "test.forced.hex").exists())
