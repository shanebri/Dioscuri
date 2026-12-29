"""Rule proofs, directed edge cases, seeded programs and lowering mutations."""

import copy
import json
import random
import unittest

from tools import pio_convert
from test_pio_convert_behavior import FIXTURES, Trace, one, pair
from test_pio_convert_rtl import spi_program
from test_pio_convert_service import compare_lowered


def profile(side_base=4, width=2, *, pindirs=False, **extra):
    return dict(side_base=side_base, initial_dirs=0 if pindirs else ((1 << width) - 1) << side_base, **extra)


def rp_config(cfg):
    names = {"initial_dirs": "directions", "initial_pins": "pins"}
    return {names.get(k, k): v for k, v in cfg.items()}


def exact(meta, result, cfg, ticks=250):
    assert not result.report["conditions"]
    trace = Trace(meta, result, **rp_config(cfg))
    for n in range(ticks):
        trace.step(gpio=(n // 5) % 2 << 9, tx=0x9A1256F0 ^ n if n % 9 == 0 else None, drain=True)
    assert trace.visited == set(trace.rp.memory)
    assert trace.edges > 3
    return trace


def spi_meta(phase):
    programs = json.loads((FIXTURES / "golden/spi.json").read_text())["programs"]
    return programs[2 + phase]


def spi_config(phase):
    return dict(
        side_base=4,
        in_base=3,
        out_base=2,
        out_count=1,
        directions=52,
        pins=32,
        entry=7 if phase else 8,
        in_right=False,
        out_right=False,
        push_threshold=8,
        pull_threshold=8,
        autopush=True,
    )


class SideSet(unittest.TestCase):
    def test_a_optional_pindirs_and_three_bits(self):
        for width, opt, dirs in (
            (2, False, False),
            (3, False, False),
            (3, True, False),
            (2, True, True),
            (2, False, True),
            (4, False, True),
            (5, False, False),
        ):
            with self.subTest(width=width, opt=opt, dirs=dirs):
                cfg = profile(width=width, pindirs=dirs)
                hold = "nop\n" if opt else ""
                mode = (" opt" if opt else "") + (" pindirs" if dirs else "")
                src = f".side_set {width}{mode}\nnop side {(1 << width) - 1}\n{hold}nop side 0"
                meta, r = one(src, cfg)
                self.assertEqual(r.verdict, "converted")
                self.assertEqual(r.report["sideset"]["added_words"], 0)
                self.assertEqual(set(r.report["sideset"]["lines"][0]["bits"].values()), {"A"})
                if opt:
                    self.assertEqual(set(r.report["sideset"]["lines"][1]["bits"].values()), {"hold"})
                if dirs:
                    for port in r.report["pin_map"].values():
                        self.assertIn(port["output"], range(8, 12))
                exact(meta, r, cfg)

    def test_b_jumps_labels_wrap_and_entry(self):
        cfg = profile(entry=1, initial_pins=48)
        meta, r = one(
            """.side_set 2
.wrap_target
set x, 1 side 3
again: jmp x-- again side 0 [3]
nop side 3 [1]
.wrap""",
            cfg,
        )
        layout = r.report["layout"]
        self.assertEqual(layout["labels"]["again"], layout["entry"])
        self.assertEqual((layout["wrap_target"], layout["wrap"]), (0, 3))
        self.assertEqual(layout["source_lines"], [4, 5, 5, 6])
        self.assertEqual(r.words[2] & 31, 1)
        self.assertEqual((r.words[2] >> 8) & 7, 2)
        exact(meta, r, cfg)
        # The fall-through from a pin branch and the taken edge carry
        # different states into the same optional side-set.
        cfg = profile(jmp_pin=9)
        meta, r = one(
            """.side_set 2 opt
nop side 3
jmp pin here
nop side 0
here: nop
set y, 3 side 0 [2]""",
            cfg,
        )
        self.assertIn("B", r.report["sideset"]["lines"][-1]["bits"].values())
        exact(meta, r, cfg)
        for pins in (0, 48):
            cfg = profile(initial_pins=pins)
            meta, r = one(".side_set 2\nset y, 3 side 0 [2]\nnop side 3", cfg)
            self.assertEqual(r.report["sideset"]["added_words"], 1)
            exact(meta, r, cfg)

    def test_start_only_change_and_upper_page(self):
        for initial, added in ((0, 1), (48, 0)):
            cfg = profile(initial_pins=initial)
            # Only the start edge can require the second bit to rise. The
            # two non-movable IRQ operations force bit 0 onto hardware.
            meta, r = one(
                """.side_set 2
set x, 1 side 3 [1]
irq 0 side 2
wait 1 irq 0 side 3""",
                cfg,
            )
            self.assertEqual(r.report["sideset"]["added_words"], added)
            exact(meta, r, cfg)
        src = ".side_set 2\n" + "".join(f"set y, 1 side {3 if i % 2 == 0 else 0} [1]\n" for i in range(16))
        src += "upper: set x, 1 side 3 [1]\nloop: jmp x-- loop side 3\nnop side 0"
        meta, r = one(src, profile())
        layout = r.report["layout"]
        self.assertEqual(layout["labels"]["upper"], 32)
        self.assertEqual(layout["labels"]["loop"], 34)
        self.assertEqual(r.words[34] & 31, 2)
        exact(meta, r, profile())

    def test_search_minimizes_added_words(self):
        cfg = profile()
        meta, r = one(".side_set 2\nset x, 1 side 2 [2]\nnop side 0", cfg)
        self.assertEqual(r.report["sideset"]["hardware_bit"], 1)
        self.assertEqual(len(r.words), 2)
        exact(meta, r, cfg)

    def test_c_exact_and_multi_lane(self):
        cfg = profile(width=3, out_base=1, out_count=2)
        meta, r = one(
            """.side_set 3
pull side 0
nop side 7
out pins, 2 side 0
out pins, 1 side 0""",
            dict(cfg, initial_dirs=cfg["initial_dirs"] | 6),
        )
        cfg["initial_dirs"] |= 6
        self.assertEqual(len(r.report["sideset"]["out_clear_bits"]), 2)
        self.assertEqual(r.report["registers"]["ROUTE"] >> 5 & 15, 4)
        trace = exact(meta, r, cfg)
        self.assertIn("pull", trace.stalls)

    def test_d_duplicate_successor_and_wrap(self):
        for reg in ("x", "y"):
            for count in (0, 1, 17):
                with self.subTest(reg=reg, count=count):
                    cfg = profile()
                    meta, r = one(
                        f""".side_set 2
set {reg}, {count} side 3 [5]
loop: jmp {reg}-- loop side 0
nop side 1 [2]
nop side 0""",
                        cfg,
                    )
                    self.assertIn("D", r.report["sideset"]["lines"][1]["bits"].values())
                    self.assertGreater(len(r.words) - 1, r.report["layout"]["wrap"])
                    trace = exact(meta, r, cfg)
                    self.assertEqual(getattr(trace.rp, reg), getattr(trace.engine, reg))
                    rp, dut = pair(meta, r, **rp_config(cfg))
                    for _ in range(count + 7):
                        rp.tick()
                        dut.step()
                    self.assertEqual((getattr(rp, reg), getattr(dut, reg)), (0xFFFFFFFF, 0xFFFFFFFF))

    def test_hub75_pulse_widths(self):
        r = pio_convert.convert_file(FIXTURES / "hub75.pio")[0]
        meta = json.loads((FIXTURES / "golden/hub75.json").read_text())["programs"][0]
        self.assertEqual(r.report["sideset"]["hardware_bit"], 1)
        self.assertEqual(r.report["layout"]["addresses"], [1, 2, 8])
        self.assertEqual(r.report["layout"]["wrap_target"], 1)
        counts = [0, 1, 8191, 3]
        rp, dut = pair(meta, r, out_base=2, out_count=5, side_base=7, directions=508, autopull=True)
        for sm in (rp, dut):
            sm.tx.extend((x << 5) | k for k, x in enumerate(counts))
        oe = r.report["pin_map"][8]["output"]
        latch = r.report["pin_map"][7]["output"]
        for count in counts:
            for t in range(17 + count):
                dut.step()
                self.assertEqual((dut.pins >> oe & 1, dut.pins >> latch & 1), (int(t < 16), int(8 <= t < 16)))
            self.assertEqual(dut.x, 0xFFFFFFFF)

    def test_spi_fed_and_starved(self):
        for phase in (0, 1):
            r = spi_program(pio_convert, FIXTURES, phase)
            self.assertEqual(r.verdict, "converted")
            self.assertEqual(r.report["sideset"]["hardware_bit"], 0)
            self.assertEqual(r.report["layout"]["entry"], 0)
            self.assertEqual(r.report["layout"]["labels"]["entry_point"], 9 - phase)
            self.assertEqual(r.report["startup"]["entry"], 9 - phase)
            self.assertEqual(r.report["sideset"]["out_clear_bits"], [] if phase else [1])
            self.assertEqual([c["code"] for c in r.report["conditions"]], ["tx_service"])
            for mode in ("fed", "starved"):
                for seed in (0, 1945, 0x5EED):
                    with self.subTest(phase=phase, mode=mode, seed=seed):
                        rng = random.Random(seed)
                        data = [(rng.getrandbits(8) if seed else i * 13) << 24 for i in range(16)]
                        inputs = [rng.getrandbits(4) if seed else (t // 3 % 2) << 3 for t in range(1024)]
                        a, b = compare_lowered(
                            spi_meta(phase),
                            r,
                            spi_config(phase),
                            mode,
                            data,
                            lambda t: (inputs[t], 0, 0),
                            seed,
                            preload=(6, 6),
                        )
                        self.assertEqual(len(a.produced), 16)
                        if mode == "starved":
                            for s in (a, b):
                                self.assertGreater(s.stalls["pull"], 0)
                                self.assertGreater(s.stalls["autopush"], 0)

    def test_spi_sdk_two_word_counterexample(self):
        for phase in (0, 1):
            r = pio_convert.convert_file(FIXTURES / "spi.pio", force=True)[2 + phase]
            self.assertEqual(r.verdict, "needs_edits")
            self.assertEqual(
                {"osr_observer"}, {v["code"] for v in r.report["reasons"] if v["severity"] == "needs_edits"}
            )
            # Isolate !OSRE from unrelated host diagnostics by preloading
            # counters on both machines as the SDK does for 8-bit transfers.
            rp, dut = pair(spi_meta(phase), r, **spi_config(phase), autopull=True)
            for sm in (rp, dut):
                sm.x = sm.y = 6
                sm.tx.extend([0xAB000000, 0xCD000000])
            cs = r.report["pin_map"][5]["output"]
            dut.step()  # New initial jump for preloaded counters.
            for _ in range(37):
                rp.tick()
                dut.step()
            self.assertEqual((rp.pins >> 5 & 1, dut.pins >> cs & 1), (0, 1))

    def test_blocked_moved_pull_has_immediate_side_effect(self):
        cfg = profile(out_base=2, out_count=1)
        cfg["initial_dirs"] |= 4
        meta, r = one(".side_set 2\npull side 3 [2]\nout pins, 1 side 0", cfg)
        rp, dut = pair(meta, r, **rp_config(cfg))
        for t in range(12):
            rp.tick()
            dut.step()
            for pin in (4, 5):
                self.assertEqual(rp.pins >> pin & 1, 1)
                self.assertEqual(dut.pins >> r.report["pin_map"][pin]["output"] & 1, 1)
            self.assertEqual(rp.stall, "pull")
            if t:
                self.assertEqual(dut.last_attempt[2].stall, "pull")
        for mode in ("fed", "starved"):
            compare_lowered(meta, r, rp_config(cfg), mode, list(range(16)), lambda t: (0, 0, 0))

    def reject(self, body, **extra):
        cfg = profile()
        cfg.update(extra)
        (r,) = pio_convert.convert(".program probe\n.side_set 2\n" + body, {"probe": cfg})
        self.assertEqual(r.verdict, "needs_edits", r.report)
        self.assertIsNone(r.words)
        reasons = [v for v in r.report["reasons"] if v["code"] == "side_width"]
        self.assertTrue(reasons, r.report)
        self.assertTrue(all(v["line"] >= 3 and "bit " in v["message"] for v in reasons))
        return " ".join(v["message"] for v in reasons)

    def test_never_move(self):
        for op in (
            "in pins, 1",
            "mov x, pins",
            "mov pins, x",
            "out pins, 1",
            "out pindirs, 1",
            "wait 1 gpio 0",
            "wait 1 pin 0",
            "wait 1 irq 0",
            "jmp pin 0",
            "irq 0",
            "irq clear 0",
            "irq wait 0",
            "push",
            "push noblock",
            "pull noblock",
            "pull ifempty noblock",
            "mov exec, x",
            "out exec, 16",
            "mov pc, null",
            "out pc, 1",
            "mov x, status",
        ):
            with self.subTest(op=op):
                self.reject(op + " side 3 [2]", in_base=0, jmp_pin=0, out_base=1, out_count=1)
        self.reject("in x, 32 side 3 [1]", autopush=True)

    def test_exclusions(self):
        for body, options, reason in (
            ("set pins, 1 side 0", {}, "already uses"),
            ("set pindirs, 1 side 0", {}, "already uses"),
            ("out pins, 1 side 0", dict(out_base=4, out_count=1), "overlap"),
            ("set x, 2 side 3", {}, "no spare"),
            ("jmp x-- 0 side 3", {}, "direct entry"),
            ("nop side 3 [1]\njmp x-- 1 side 0", {}, "two spare"),
            ("nop side 3 [3]\njmp x-- 1 side 0\nnop side 1", {}, "duplicable"),
            ("jmp 2 side 0 [1]\nnop side 3 [4]\njmp x-- 2 side 3", {}, "preceding"),
            ("nop side 3\nout pins, 2 side 0", dict(out_base=2, out_count=1), "exceeds"),
            ("nop side 3\nout pins, 1 side 0\nmov pins, x side 0", dict(out_base=2, out_count=1), "MOV PINS"),
            (
                "nop side 3\nout pins, 1 side 0\nout pindirs, 1 side 0",
                dict(out_base=2, out_count=1),
                "OUT PINDIRS",
            ),
            (
                "nop side 3\nout pins, 1 side 0\nnop side 3\nout pins, 1 side 3",
                dict(out_base=2, out_count=1),
                "every OUT",
            ),
            ("nop side 3\nout pins, 1 side 0", dict(out_base=2, out_count=1, autopull=True), "stalled OUT"),
            (".origin 0\nset x, 1 side 3 [1]", {}, "fixed-origin"),
            ("set x, 1 side 3 [1]\n" + "nop side 0\n" * 30 + "jmp 0 side 0", {}, "page"),
        ):
            with self.subTest(body=body):
                self.assertIn(reason, self.reject(body, **options))

    def test_additional_exclusions(self):
        self.assertIn(
            "64 words",
            self.reject(
                "".join(
                    f"set x, 1 side 3 [5]\nloop{i}: jmp x-- loop{i} side 0\nnop side 3 [2]\n"
                    for i in range(10)
                )
            ),
        )
        self.assertIn("address-dependent", self.reject("here: set x, here side 3 [2]"))
        self.assertIn("invalid side-set", self.reject("nop side 3", side_base=29, initial_dirs=1 << 29))
        cfg = profile()
        cfg.update(initial_x=2, entry=1)
        _, r = one(".side_set 2\nnop side 0\n.wrap_target\nnop side 3", cfg)
        self.assertEqual(r.words[0], 2)
        self.assertEqual(r.report["layout"]["wrap_target"], 2)
        self.assertIn(
            "host SET",
            self.reject(
                """nop side 3
% c-sdk {
pio_sm_init(pio, sm, 0, &c);
pio_sm_exec(pio, sm, pio_encode_set(pio_pins, 1));
%}""",
                set_base=2,
                set_count=1,
            ),
        )
        for source in (
            """.side_set 2 pindirs
nop side 3
out pins, 1 side 0""",
            """.side_set 2 opt
nop side 3
out pins, 1 side 0
out pins, 1""",
        ):
            cfg = dict(out_base=2, out_count=1, side_base=4, initial_dirs=52)
            (r,) = pio_convert.convert(".program probe\n" + source, {"probe": cfg})
            self.assertEqual(r.verdict, "needs_edits")
            self.assertTrue(any(i["code"] == "side_width" for i in r.report["reasons"]))
        (r,) = pio_convert.convert(
            ".program probe\n.side_set 2\npull side 3 [1]\npush noblock side 3\nnop side 0",
            {"probe": profile()},
        )
        self.assertEqual(r.verdict, "needs_edits")
        self.assertIn("nonblocking", {i["code"] for i in r.report["reasons"]})

    def test_static_guard_checks_actual_route_and_wrap(self):
        from unittest.mock import patch
        from tools import pio_convert_sideset as lower

        original = lower._arrange

        def wrong_wrap(*args):
            plan = original(*args)
            plan.bottom = 1
            return plan

        with patch.object(lower, "_arrange", wrong_wrap):
            self.assertIn("source line", self.reject("nop side 3\nnop side 0"))
        route = lower.config.route

        def wrong_width(*args):
            mapping, waits, regs = route(*args)
            regs["ROUTE"] -= 1 << 5
            return mapping, waits, regs

        with patch.object(lower.config, "route", wrong_width):
            self.assertIn(
                "edge proof",
                self.reject("nop side 3\nout pins, 1 side 0", out_base=2, out_count=1, initial_dirs=52),
            )

    def test_seeded_multibit_programs(self):
        rng = random.Random(0xA2D105)
        accepted = 0
        for case in range(256):
            width = rng.choice([2, 3, 4])
            mask = (1 << width) - 1
            pin_dirs = bool(rng.getrandbits(1))
            opt = width < 4 and bool(rng.getrandbits(1))
            mode = (" opt" if opt else "") + (" pindirs" if pin_dirs else "")
            maximum = (1 << (5 - width - int(opt))) - 1
            cfg = profile(width=width, pindirs=pin_dirs)
            data = [rng.getrandbits(32) for _ in range(10)]
            ops = []
            if case % 8 == 0:
                ops = ["wait 1 gpio 1 side 0", f"irq 0 side {mask} [1]"]
            elif case % 8 == 1:
                # Exercise D after a moved autopulling OUT with both zero
                # and nonzero counters and a variable surviving delay.
                width = 2
                mode = " pindirs" if pin_dirs else ""
                cfg = profile(pindirs=pin_dirs, autopull=True)
                data = [0, 1] + [w % 31 for w in data]
                reg = rng.choice(["x", "y"])
                ops = [f"out {reg}, 32 side 3 [{rng.randint(3, 7)}]", f"loop: jmp {reg}-- loop side 0"]
            else:
                # Blocking transfers exercise B with one or more SET bits.
                # The third group needs C on multiple lanes at once.
                ops = [f"pull side {mask} [{rng.randint(1, maximum)}]"]
                if case % 8 == 2:
                    cfg = profile(width=width, out_base=1, out_count=2)
                    cfg["initial_dirs"] |= 6
                    mode = " opt" if opt else ""
                    ops.append(f"out pins, {rng.randint(1, 2)} side 0")
                else:
                    ops.append(f"out x, {rng.randint(1, 32)} side {mask}")
                for _ in range(rng.randint(1, 5)):
                    if opt and rng.random() < 0.3:
                        ops.append("nop")
                    else:
                        op = rng.choice(["nop", "set y, 2", "mov y, x", "mov isr, !y", "in x, 5"])
                        ops.append(f"{op} side {rng.randint(0, mask)} [{rng.randint(1, maximum)}]")
                ops.append("nop side 0")
            body = f".side_set {width}{mode}\n" + "\n".join(ops)
            source = ".program probe\n" + body
            with self.subTest(case=case):
                (r,) = pio_convert.convert(source, {"probe": cfg})
                if case % 8 == 0:
                    self.assertEqual(r.verdict, "needs_edits")
                    continue
                self.assertEqual(r.verdict, "converted", r.report)
                self.assertEqual([c["code"] for c in r.report["conditions"]], ["tx_service"])
                accepted += 1
                (meta,) = pio_convert.parse(source)["programs"]
                for service in ("fed", "starved"):
                    compare_lowered(meta, r, rp_config(cfg), service, data, lambda t: (0, 0, 0), case)
        self.assertGreaterEqual(accepted, 224)

    def test_rule_mutations(self):
        for rule, body in (
            ("A", "nop side 3\nnop side 0"),
            ("B", "set x, 2 side 3 [3]\nnop side 0"),
            ("C", "nop side 3\nout pins, 1 side 0"),
            ("D", "set x, 1 side 3 [5]\nloop: jmp x-- loop side 0"),
        ):
            with self.subTest(rule=rule):
                cfg = profile()
                if rule == "C":
                    cfg.update(out_base=2, out_count=1, initial_dirs=52)
                meta, good = one(".side_set 2\n" + body, cfg)
                self.assertTrue(any(rule in r["bits"].values() for r in good.report["sideset"]["lines"]))
                exact(meta, good, cfg)
                bad = copy.deepcopy(good)
                if rule == "A":
                    bad.words[0] ^= 1
                elif rule == "B":
                    bad.words[1] += 1 << 8
                elif rule == "C":
                    bad.report["registers"]["ROUTE"] -= 1 << 5
                else:
                    # Omit the T-2 decrement, giving the pulse one extra tick.
                    test = bad.report["layout"]["labels"]["loop"] - 4
                    bad.words[test] &= ~(7 << 5)
                trace = Trace(meta, bad, **rp_config(cfg))
                with self.assertRaises(AssertionError):
                    for _ in range(60):
                        trace.step()
