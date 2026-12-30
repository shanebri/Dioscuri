"""SDK input, raw RP2040 SM_INSTR startup, relocated one-shot words and GPIO overrides."""

import copy
import unittest

from tools import pio_convert, pio_convert_c
from test_pio_convert_behavior import pair, one, Trace


def sdk(actions, body="nop", *, before="", entry="offset", enable=True):
    return f"""{body}
% c-sdk {{
static inline void init(PIO pio, uint sm, uint offset, uint pin, uint data, bool invert) {{
    pio_sm_config c = probe_program_get_default_config(offset);
    {before}
    pio_sm_init(pio, sm, {entry}, &c);
    {actions}
    {"pio_sm_set_enabled(pio, sm, true);" if enable else ""}
}}
%}}"""


def run(source, **cfg):
    return pio_convert.convert(".program probe\n" + source, {"probe": cfg})[0]


def execute(*words):
    return "\n".join(f"pio_sm_exec(pio, sm, {word});" for word in words)


def issue(rp, *words):
    for word in words:
        rp.exec(word)
        rp.tick()
        assert rp.stall is None and rp.injected is None


def registers(rp, engine):
    assert (rp.x, rp.y, rp.isr, rp.shifted_in, rp.osr, rp.shifted_out) == (
        engine.x,
        engine.y,
        engine.isr,
        engine.in_count,
        engine.osr,
        engine.out_count,
    )


class Expressions(unittest.TestCase):
    def test_integer(self):
        for expression, value in (
            ("~0u", 0xFFFFFFFF),
            ("1ull << 38", 1 << 38),
            ("((uint8_t)0x1fe) >> 1", 127),
            ("(uint32_t)-1 >> 30", 3),
            ("4+5*3<<1", 38),
            ("077 & 0x1f", 31),
            ("(bool)4 ? 1 : missing", 1),
            ("!false && 7 > 2 && (4 != 3)", 1),
            ("-9/4", -2),
            ("-9%4", -1),
            ("0 ? 1 : 1 ? 2 : 3", 2),
            ("1 || missing", 1),
            ("(2+3)^((1<<4)-1)", 10),
        ):
            with self.subTest(expression=expression):
                self.assertEqual(pio_convert_c.integer(expression, {}), value)
        for expr in (
            "1/0",
            "foo(8)",
            "__import__('os')",
            "3, 7",
            "3++",
            "data.x",
            "1u << 32",
            "0x10000000000000000",
            "-1 << 1",
            "2;doit()",
            "1u-",
        ):
            with self.subTest(expr=expr), self.assertRaises((ValueError, ArithmeticError)):
                pio_convert_c.integer(expr, {})

    def test_constants_params_and_priority(self):
        src = sdk(
            execute("pio_encode_set(pio_x, count)"),
            ".define public WIDTH 3\nset pins, 1",
            before="""#define WIDTH_PLUS probe_WIDTH + 1
            const uint count = WIDTH_PLUS * 2;
            const uint base = (uint8_t)(pin + 256);
            sm_config_set_set_pins(&c, base, WIDTH);
            pio_sm_set_pindirs_with_mask64(pio,sm,~0ull,((1ull<<probe_WIDTH)-1)<<base);
            gpio_set_outover(base, invert ? GPIO_OVERRIDE_INVERT : GPIO_OVERRIDE_NORMAL);""",
        )
        r = run(src, params=dict(pin=5, invert=True))
        self.assertEqual(r.verdict, "converted", r.report)
        self.assertEqual(r.report["registers"]["X"], 5)
        self.assertEqual(r.report["config"]["initial_dirs"], 224)
        self.assertEqual(r.report["config"]["output_invert"], 32)
        self.assertEqual(r.report["missing_params"], [])
        r = run(src)
        self.assertIn("pin", r.report["missing_params"])
        self.assertEqual(r.verdict, "needs_edits")
        r = run(src, initial_dirs=28, set_base=2, output_invert=0, initial_x=8)
        self.assertEqual(r.verdict, "unchanged", r.report)
        self.assertEqual(r.report["registers"]["X"], 8)
        self.assertFalse(r.report["missing_params"])

    def test_no_guess(self):
        for before in (
            "if (invert) sm_config_set_in_pins(&c,4);",
            "sm_config_set_in_pins(&c,2); sm_config_set_in_pins(&c,3);",
            "const uint base = pin + 2; sm_config_set_in_pins(&c,base);",
            "sm_config_set_in_pins(&c,unknown(pin));",
            "#define LOOP LOOP\nsm_config_set_in_pins(&c,LOOP);",
            "sm_config_set_in_pins(&other,2);",
        ):
            with self.subTest(before=before):
                r = run(sdk("", "in pins,1", before=before))
                self.assertEqual(r.verdict, "needs_edits", r.report)
        for params in (1, {"pin": "6"}, {"bad name": False}, {"data": 1 << 65}):
            self.assertEqual(run(sdk(""), params=params).verdict, "needs_edits")

    def test_call_identity_and_stop(self):
        set_x = execute("pio_encode_set(pio_x, 7)")
        aliases = "PIO block=pio; uint which=sm;"
        good = sdk(set_x.replace("pio, sm", "block, which"), before=aliases)
        self.assertEqual(run(good).report["registers"]["X"], 7)
        for obstacle in (
            "pio_sm_set_enabled(pio, sm, true);",
            "pio_sm_set_enabled(pio, other, true);",
            "pio_sm_init(pio,sm,offset,&c);",
            "pio_sm_put(other, sm, 7);",
            "pio_sm_put(pio, other, 7);",
            "pio_sm_exec(pio, other, 0xe022);",
            "pio_sm_exec(other, sm, 0xe022);",
            "if (invert)",
            "unmodeled(pio,sm);",
            "sm++;",
            "uint which=sm; which=3;",
            "sm=0;",
            "pio=pio1;",
            "return;",
            "pio_sm_exec(pio, sm, data);",
            "pio_sm_exec(pio, sm, 0xc000);",
        ):
            with self.subTest(obstacle=obstacle):
                r = run(sdk(obstacle + " " + set_x))
                self.assertEqual(r.verdict, "needs_edits", r.report)
                self.assertNotIn("X", r.report["registers"])
        r = run(sdk(set_x).replace("%}", "void second(){pio_sm_init(q,2,0,&c);pio_sm_exec(q,2,0xe021);}\n%}"))
        self.assertEqual(r.verdict, "needs_edits")
        self.assertNotIn("X", r.report["registers"])


class Startup(unittest.TestCase):
    def test_order_and_preloads(self):
        actions = """pio_sm_put(pio, sm, data);
        pio_sm_put(pio, sm, 0xaabbccdd);
        """ + execute(
            "pio_encode_pull(false,true)",
            "pio_encode_out(pio_x, 8)",
            "pio_encode_mov_reverse(pio_y,pio_x)",
            "pio_encode_mov(pio_isr,pio_osr)",
            "pio_encode_mov_not(pio_osr,pio_y)",
        )
        for right in (False, True):
            meta, r = one(
                sdk(actions, "out y,32\npull\nmov x,osr"), dict(params=dict(data=0x12345678), out_right=right)
            )
            self.assertEqual(r.report["initial_tx"], [0xAABBCCDD])
            self.assertIn("0xaabbccdd", " ".join(r.report["setup"]))
            self.assertTrue({"X", "Y", "ISR", "OSR"} <= r.report["registers"].keys())
            rp, engine = pair(meta, r, out_right=right)
            rp.tx.extend([0x12345678, 0xAABBCCDD])
            issue(rp, 0x80A0, 0x6028, 0xA051, 0xA0C7, 0xA0EA)
            engine.tx.extend(r.report["initial_tx"])
            registers(rp, engine)
            for _ in range(3):
                rp.tick()
                engine.step()
                self.assertEqual(rp.tx, engine.tx)
                registers(rp, engine)
            self.assertEqual(rp.x, 0xAABBCCDD)
        self.assertIn("data", run(sdk(actions)).report["missing_params"])

    def test_osr_and_isr_counts(self):
        for operations in (("0xa0e3", "0x6021"), ("0x60c8",), ("0x60c0",)):
            r = run(sdk(execute(*operations)))
            self.assertIn("startup_count", [i["code"] for i in r.report["reasons"]])
        for operations in (("0x60c8", "0xa0c6"), ("0xa0e3", "0x6020"), ("0xa0e3",)):
            meta, r = one(sdk(execute(*operations)))
            rp, dut = pair(meta, r)
            issue(rp, *(int(x, 16) for x in operations))
            registers(rp, dut)
        self.assertEqual(r.report["registers"]["OSR"], 0)
        self.assertIn("RESUME", r.report["setup"][-1])

    def test_autopull_barrier(self):
        src = sdk(
            "pio_sm_put(pio, sm, 0x19); "
            + execute("0x80a0")
            + "pio_sm_put(pio, sm, 0x77); "
            + execute("0x80a0"),
            "out x,32",
        )
        for auto in (False, True):
            meta, r = one(src, dict(autopull=auto))
            rp, dut = pair(meta, r, autopull=auto)
            for word in (25, 119):
                rp.tx.append(word)
                issue(rp, 0x80A0)
            registers(rp, dut)
            self.assertEqual(r.report["initial_tx"], [119] if auto else [])
            self.assertEqual(list(rp.tx), r.report["initial_tx"])
            self.assertNotIn("startup", r.report)
        r = run(sdk("pio_sm_put(pio, sm, 42);" + execute("pio_encode_pull(false,false)")))
        self.assertEqual(r.report["registers"]["OSR"], 42)
        self.assertEqual(
            run(sdk("pio_sm_put(pio,sm,7);" + execute("0xe020"), "out x,32"), autopull=True).verdict,
            "needs_edits",
        )

    def test_invalid_sequence(self):
        r = run(sdk("pio_sm_put(pio,sm,12);" + execute("0xa0e3"), "out x,32"), autopull=True)
        self.assertEqual(r.verdict, "needs_edits")
        self.assertIn("startup_fifo", [i["code"] for i in r.report["reasons"]])
        for actions in (
            execute("0x80a0", "0xe021"),
            execute("0x20a0", "0xe022"),
            execute("0x20c1"),
            execute("0xe060"),
            execute("0xa020"),
            execute("0x6000"),
            execute("0x6081"),
            execute("0x4000"),
            execute("0xc000"),
            execute("0xa081"),
            execute("0x0040"),
            execute("0xe121"),
            execute("0x8080"),
            "pio_sm_put(pio, sm, 1);" * 5,
        ):
            with self.subTest(actions=actions):
                self.assertEqual(run(sdk(actions)).verdict, "needs_edits")
        for action in ("pio_sm_put(pio,sm,1);", execute("0x80a0")):
            self.assertEqual(run(sdk(action), fifo_join="rx").verdict, "needs_edits")
        self.assertEqual(run(sdk(execute("0x6020"), "out x,1"), autopull=True).verdict, "needs_edits")

    def test_jmp_and_pc_zero(self):
        body = "nop\npublic body: set y,1\njmp body"
        action = "pio_encode_jmp(offset + probe_offset_body)"
        for preload in (False, True):
            meta, r = one(sdk(execute(*(["0xe024"] if preload else []), action), body))
            rp, dut = pair(meta, r)
            if preload:
                issue(rp, 0xE024)
                self.assertEqual(dut.pc, 0)
                dut.step()
            issue(rp, 1)
            self.assertEqual(dut.pc, r.report["layout"]["labels"]["body"])
            for _ in range(8):
                rp.tick()
                dut.step()
                registers(rp, dut)
                self.assertEqual(dut.pc, rp.pc + preload)
        self.assertEqual(run(sdk(execute("pio_encode_jmp(7)"))).verdict, "needs_edits")

    def test_direct_or_delay_jump(self):
        body = "set y,2\npublic body: set x,3\nnop"
        for delay in (0, 1, 4):
            src = sdk(
                execute("0xe026", f"pio_encode_wait_gpio(1,7)|pio_encode_delay({delay})"),
                body,
                entry="offset+probe_offset_body",
            )
            meta, r = one(src)
            for start in (0, 7):
                rp, dut = pair(meta, r, entry=1)
                issue(rp, 0xE026)
                rp.exec(0x2087 | delay << 8)
                for t in range(start + delay + 12):
                    rp.tick(128 if t >= start else 0)
                    dut.step((1 << r.report["pin_map"][7]["input"]) if t >= start else 0)
                    registers(rp, dut)
                    if t >= start + delay:
                        self.assertEqual(r.report["layout"]["addresses"][rp.pc], dut.pc)
                self.assertEqual((rp.x, rp.y), (3, 2))
                self.assertTrue(any("missed" in msg for msg in r.report["setup"]))

    def test_layout_refusals(self):
        for body in (
            ".origin 0\nnop",
            "out pc,1\nnop",
            "mov pc,null",
            "mov exec,x",
            "here: set x,here",
            "nop\n" * 31 + "jmp 0",
        ):
            with self.subTest(body=body):
                self.assertEqual(run(sdk(execute("0x80a0"), body)).verdict, "needs_edits")
        body = "nop\n.wrap_target\nnop"
        self.assertEqual(run(sdk(execute("0x80a0"), body, entry="offset+1")).verdict, "needs_edits")
        r = run(sdk(execute("0x80a0"), "nop\n" * 31 + "jmp 31"))
        self.assertEqual(r.words[-1], 0)
        self.assertEqual(r.report["layout"]["addresses"][-1], 32)

    def test_sideset_stall_split_and_wrap(self):
        body = ".side_set 1\nset x,3 side 1\nset y,2 side 0"
        meta, r = one(
            sdk(execute("pio_encode_pull(false,true) | pio_encode_delay(13)"), body),
            dict(side_base=2, initial_dirs=4, initial_pins=4),
        )
        self.assertEqual(r.report["layout"]["wrap_target"], 2)
        self.assertEqual(r.report["layout"]["source_lines"][:2], [r.report["startup"]["line"]] * 2)

        def trace(result, start):
            t = Trace(meta, result, side_base=2, pins=4, directions=4)
            t.rp.exec(0x8DA0)
            for tick in range(35):
                t.step(tx=91 if tick == start else None)
                registers(t.rp, t.engine)
            self.assertEqual(t.pops, 1)
            self.assertGreater(t.edges, 8)

        for start in (0, 8):
            trace(r, start)
        for wrap in (False, True):
            broken = copy.deepcopy(r)
            if wrap:
                broken.report["registers"]["EXECCTRL"] &= ~31
            else:
                broken.words[1] -= 1 << 8
            with self.assertRaises(AssertionError):
                trace(broken, 6)

    def test_invert_set_and_multibit(self):
        for multi in (False, True):
            body = ".side_set 2\nnop side 3\nnop side 0" if multi else "set pins,3\nset pins,0"
            group = dict(side_base=2) if multi else dict(set_base=2, set_count=2)
            actions = execute("pio_encode_pull(false,true) | pio_encode_delay(2)") if multi else ""
            source = sdk(actions, body, before="gpio_set_outover(2, GPIO_OVERRIDE_INVERT);")
            if multi:
                refused = run(source, **group, initial_dirs=12, initial_pins=12)
                self.assertEqual(refused.verdict, "needs_edits")
                self.assertIn("shortens the delay", str(refused.report["reasons"]))
            meta, r = one(source, dict(group, initial_dirs=12, initial_pins=4))
            rp, dut = pair(meta, r, **group, pins=4, directions=12)
            if multi:
                rp.exec(0x82A0)
                self.assertEqual(r.report["sideset"]["hardware_bit"], 0)
            for t in range(25):
                for pin in (2, 3):
                    idx = r.report["pin_map"][pin]["output"]
                    self.assertEqual((rp.pins ^ 4) >> pin & 1, dut.pins >> idx & 1)
                if t == 5:
                    rp.tx.append(15)
                    dut.tx.append(15)
                rp.tick()
                dut.step()
            self.assertEqual(rp.osr, dut.osr)
        for body in ("mov pins,x", "out pins,1", "set pindirs,1", "nop"):
            r = run(
                sdk("", body),
                out_base=2,
                out_count=1,
                set_base=2,
                set_count=1,
                initial_dirs=4,
                output_invert=4,
            )
            self.assertIn("output_invert", [i["code"] for i in r.report["reasons"]])

    def test_encoded_sideset_and_public_address(self):
        source = sdk(
            execute(
                "pio_encode_jmp(address)",
                "pio_encode_wait_pin(true,0)|pio_encode_sideset(1,1)|pio_encode_delay(12)",
            ),
            ".side_set 1\nnop side 1\npublic here: nop side 0",
            before="const uint address=offset+probe_offset_here;",
        )
        meta, r = one(source, dict(side_base=3, in_base=2, initial_dirs=8))
        self.assertEqual(r.report["startup"]["addresses"], [0, 1, 2])
        self.assertEqual(r.report["layout"]["labels"]["here"], 4)
        rp, dut = pair(meta, r, side_base=3, in_base=2, directions=8)
        issue(rp, 1)
        rp.exec(0x3CA0)
        for t in range(45):
            rp.tick(4 if t >= 5 else 0)
            dut.step((1 << r.report["pin_map"][2]["input"]) if t >= 5 else 0)
            self.assertEqual(rp.pins >> 3 & 1, dut.pins >> r.report["pin_map"][3]["output"] & 1)
            if t >= 17:
                self.assertEqual(dut.pc, r.report["layout"]["addresses"][rp.pc])

    def test_moved_startup_pull_counterexample(self):
        cfg = dict(side_base=2, initial_dirs=12, initial_pins=12)
        body = ".side_set 2\nnop side 3\nnop side 0"
        self.assertEqual(run(sdk(execute("0x82a0"), body), **cfg).verdict, "needs_edits")
        # Force the tempting lowering by presenting the same PULL as a
        # regular instruction, where a service condition permits rule B.
        meta, r = one(".side_set 2\npull side 0 [2]\n.wrap_target\nnop side 3\nnop side 0", cfg)
        self.assertIn("B", r.report["sideset"]["lines"][0]["bits"].values())
        rp, dut = pair(meta, r, side_base=2, directions=12, pins=12, entry=1)
        rp.exec(0x82A0)
        rise = [None, None]
        for tick in range(10):
            if tick == 5:
                rp.tx.append(123)
                dut.tx.append(123)
            rp.tick()
            dut.step()
            for index, level in enumerate(
                (rp.pins >> 2 & 1, dut.pins >> r.report["pin_map"][2]["output"] & 1)
            ):
                if level and rise[index] is None:
                    rise[index] = tick
        self.assertEqual(rise, [8, 7])
