"""Differential checks at the SM tick boundary, with no latency allowance."""

import copy
import json
from pathlib import Path
import random
import unittest

from tools import pio_convert as converter
from tools.pio_reference import Engine, RESUME, START
from tools.rp2040_pio_model import StateMachine

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "test/fixtures/pico_examples"
SELECTORS = dict(
    X=0,
    Y=1,
    OSR=2,
    PINS=4,
    ISR=3,
    SHIFTCTRL=16,
    EXECCTRL=17,
    PINCTRL=18,
    DIVIDER=19,
    ROUTE=22,
    DIRS=23,
    OD=24,
    FILTER=25,
)
# Independent inputs to the original machine. No deriving RP settings from
# converted registers, inferred SDK defaults or the allocator's outputs.
PROFILES = {
    "addition": {},
    "apa102_rgb555": dict(out_base=2, out_count=1, set_base=3, set_count=1, directions=12),
    "blink": dict(set_base=2, set_count=1, directions=4),
    "hello": dict(out_base=2, out_count=1, directions=4),
    "pwm": dict(side_base=2, directions=4),
    "quadrature_encoder": dict(in_base=2, jmp_pin=2, in_right=False),
    "squarewave": dict(set_base=2, set_count=1),
    "squarewave_fast": dict(set_base=2, set_count=1),
    "squarewave_wrap": dict(set_base=2, set_count=1),
}


def pair(meta, result, **rp_config):
    ss = meta["sideset"] or dict(size=0, optional=False, pindirs=False)
    origin = max(meta["origin"], 0)
    original = [int(row["hex"], 16) for row in meta["instructions"]]
    # RP2040 SDK loader adds the load offset to each JMP in memory.
    original = [w + origin if w < 0x2000 else w for w in original]
    rp = StateMachine(
        original,
        origin=origin,
        wrap_target=meta["wrapTarget"],
        wrap=meta["wrap"],
        side_count=ss["size"] - ss["optional"],
        optional=ss["optional"],
        side_pindirs=ss["pindirs"],
        **rp_config,
    )
    engine = Engine(imem_addr_w=6)
    address = result.report["layout"]["origin"]
    engine.imem[address : address + len(result.words)] = result.words
    for reg, value in result.report["registers"].items():
        if value is not None:
            engine.step(word_write=(SELECTORS[reg], value))
    engine.step(control=RESUME if {"ISR", "OSR", "X", "Y"} & result.report["registers"].keys() else START)
    return rp, engine


class Trace:
    def __init__(self, meta, result, *, od=0, **rp_config):
        self.rp, self.engine = pair(meta, result, **rp_config)
        self.mapping = result.report["pin_map"]
        self.od = od
        self.visited = set()
        self.edges = self.pushes = self.pops = 0
        self.stalls = set()
        self.tick_number = 0
        self.last = self.compare()

    def compare(self):
        rp, e = self.rp, self.engine
        before = []
        after = []
        for pin, ports in self.mapping.items():
            if ports["output"] is None:
                continue
            dest = ports["output"]
            # Compare both programmed state and electrical OE/data. The
            # declared open-drain wiring on the RP side is external.
            for states, levels, dirs, od, index in (
                (before, rp.pins, rp.directions, self.od, pin),
                (after, e.pins, e.directions | 255, e.open_drain, dest),
            ):
                value, direction, drain = ((v >> index) & 1 for v in (levels, dirs, od))
                states.append((value, direction, value & ~drain, direction & ~(drain & value)))
        got = (after, e.tx, e.rx, e.irq)
        expected = (before, rp.tx, rp.rx, rp.irq)
        assert not e.fault and e.running
        assert got == expected, (self.tick_number, got, expected, rp.pc, e.pc)
        return before

    def step(self, gpio=0, tx=None, drain=False, clear=0, set_irq=0):
        rp, e = self.rp, self.engine
        self.tick_number += 1
        for sm in (rp, e):
            if tx is not None and len(sm.tx) < 4:
                sm.tx.append(tx)
            if drain and sm.rx:
                sm.rx.popleft()
            sm.irq = (sm.irq & ~clear) | set_irq
        inputs = sum(
            ((gpio >> pin) & 1) << port["input"]
            for pin, port in self.mapping.items()
            if port["input"] is not None
        )
        # step() takes synchronized levels. No phase shift between models.
        while e.divider_left:
            e.step(inputs)
        old_tx = e.tx[0] if e.tx else None
        rp.tick(gpio)
        e.step(inputs)
        effect = e.last_attempt[2] if e.last_attempt else None
        if effect and effect.stall:
            self.stalls.add(effect.stall)
        popped = old_tx if effect and effect.pop_tx else None
        pushed = effect.push_rx if effect else None
        assert (popped, pushed) == (rp.popped, rp.pushed), (
            self.tick_number,
            popped,
            pushed,
            rp.popped,
            rp.pushed,
        )
        self.pops += popped is not None
        self.pushes += pushed is not None
        if rp.retired is not None:
            self.visited.add(rp.retired)
        pins = self.compare()
        self.edges += pins != self.last
        self.last = pins


def one(source, config=None, force=False):
    source = ".program probe\n" + source
    (result,) = converter.convert(source, {"probe": config or {}}, force=force)
    assert result.words is not None, result.report
    return converter.parse(source)["programs"][0], result


class Differential(unittest.TestCase):
    def test_fixture_coverage(self):
        checked = set()
        for file in sorted(FIXTURES.glob("*.pio")):
            golden = json.loads((FIXTURES / "golden" / f"{file.stem}.json").read_text())
            for meta, result in zip(golden["programs"], converter.convert_file(file), strict=True):
                if result.verdict not in ("unchanged", "converted"):
                    continue
                if result.report["conditions"]:
                    continue  # Covered in both modes in test_pio_convert_service.
                name = result.name
                self.assertEqual(meta["name"], name)
                checked.add(name)
                for seed in (None, 0x2040, 0xD105):
                    with self.subTest(program=name, seed=seed):
                        trace = Trace(meta, result, **PROFILES[name])
                        if name == "pwm":
                            trace.rp.isr = 15
                        if name == "apa102_rgb555":
                            trace.rp.isr = trace.rp.y = 255
                        rand = random.Random(seed) if seed is not None else None
                        for tick in range(14000 if name == "apa102_rgb555" else 1600):
                            if rand:
                                gpio = rand.getrandbits(30)
                                data = rand.randrange(16) if rand.random() < 0.08 else None
                                drain = rand.random() < 0.08
                            else:
                                gpio = (0, 1, 3, 2, 0, 2, 3, 1)[(tick // 13) % 8] << 2
                                data = tick // 23 % 12 if tick % 23 == 0 else None
                                drain = tick % 17 == 0
                            trace.step(
                                gpio,
                                data
                                if name in ("addition", "blink", "hello", "pwm", "apa102_rgb555")
                                else None,
                                drain,
                            )
                        if name == "quadrature_encoder" and not rand:
                            # Extend the original trace with all sixteen prior/current phase pairs.
                            for phase in (0, 0, 1, 0, 2, 0, 3, 1, 1, 2, 1, 3, 2, 2, 3, 3, 0):
                                for _ in range(15):
                                    trace.step(phase << 2, drain=True)
                        if name in ("addition", "quadrature_encoder"):
                            self.assertGreater(trace.pushes, 10)
                        else:
                            self.assertGreater(trace.edges, 10)
                        if name in ("addition", "hello", "pwm", "apa102_rgb555"):
                            self.assertGreater(trace.pops, 10)
                        if name == "blink":
                            self.assertEqual(trace.pops, 1)
                        self.assertEqual(trace.visited, set(trace.rp.memory))
        self.assertEqual(checked, set(PROFILES))

    def test_split_branches_and_wrap(self):
        meta, result = one(
            """.side_set 1
.wrap_target
set x, 1 side 0 [12]
public start: jmp x-- start side 1 [15]
set pins, 1 side 0 [8]
set pins, 0 side 1 [9]
.wrap""",
            dict(set_base=4, set_count=1, side_base=3, initial_dirs=24),
        )
        self.assertEqual(result.verdict, "converted")
        layout = result.report["layout"]
        self.assertEqual((layout["wrap_target"], layout["wrap"], layout["labels"]["start"]), (0, 7, 2))
        trace = Trace(meta, result, set_base=4, set_count=1, side_base=3, directions=24)
        for _ in range(150):
            trace.step()
        self.assertEqual(trace.visited, {0, 1, 2, 3})
        self.assertGreaterEqual(trace.edges, 4)

    def test_unconditional_and_conditional_paths(self):
        for condition in ("", "!x", "!y", "y--", "x!=y", "!osre"):
            for data in (0, 1):
                with self.subTest(condition=condition, data=data):
                    meta, result = one(
                        f""".side_set 1
set x, {data} side 0 [8]
set y, {data} side 1
jmp {condition} skip side 0 [11]
nop side 1
skip: nop side 0 [9]
jmp 0 side 1 [15]""",
                        dict(side_base=0, initial_dirs=1),
                    )
                    trace = Trace(meta, result, directions=1)
                    for _ in range(200):
                        trace.step()
                    self.assertGreater(trace.edges, 6)
                    self.assertIn(5, trace.visited)

    def test_stalled_effects_and_moved_entry(self):
        meta, result = one(
            """.side_set 1
nop side 0 [11]
.wrap_target
pull side 1 [15]
wait 1 pin 0 side 0 [8]
out pins, 1 side 1 [13]
in pins, 1 side 0 [10]
push side 1 [11]
.wrap""",
            dict(entry=1, in_base=9, out_base=3, out_count=1, side_base=2, initial_dirs=12),
        )
        self.assertEqual(result.report["layout"]["entry"], 2)
        trace = Trace(meta, result, entry=1, in_base=9, out_base=3, out_count=1, side_base=2, directions=12)
        for tick in range(900):
            trace.step(gpio=(tick >= 48) << 9, tx=1 if tick > 5 else None, drain=tick > 520)
            if tick < 6:
                self.assertEqual(trace.rp.pins, 4)
        self.assertTrue({"pull", "gpio", "push"} <= trace.stalls)
        self.assertGreater(trace.pushes, 5)
        self.assertEqual(trace.visited, set(range(1, 6)))

    def test_irq_flags_and_relative_wrap(self):
        meta, result = one(
            """.side_set 1
irq set 7 rel side 1
wait 1 irq 7 rel side 0 [10]
irq wait 1 side 1 [12]
wait 0 irq 1 side 0 [9]""",
            dict(side_base=3, sm=2, irq_roles={"1": "host"}, initial_dirs=8),
        )
        trace = Trace(meta, result, sm=2, side_base=3, directions=8)
        for t in range(150):
            trace.step(clear=2 if t % 20 == 0 else 0)
            if t == 0:
                self.assertEqual(trace.rp.irq, 32)
            if t == 1:
                self.assertEqual(trace.rp.irq, 0)
        self.assertIn("irq_ack", trace.stalls)
        self.assertGreater(trace.edges, 8)
        self.assertEqual(trace.visited, set(range(4)))

    def test_raw_clear_ignores_wait(self):
        meta, result = one("irq 0\n.word 0xc060")
        self.assertEqual(result.words, [0xC000, 0xC040])
        self.assertEqual(result.verdict, "converted")
        trace = Trace(meta, result)
        for expected in (1, 0, 1, 0):
            trace.step()
            self.assertEqual(trace.rp.irq, expected)

    def test_pads_readback_and_overlap(self):
        meta, result = one(
            """.side_set 1 opt pindirs
set pindirs, 0 side 1
out pindirs, 2
set pins, 1 side 1
wait 1 gpio 18
in pins, 2 side 0
push noblock""",
            dict(
                side_base=18,
                set_base=18,
                set_count=2,
                out_base=18,
                out_count=2,
                in_base=18,
                open_drain=1 << 18,
            ),
        )
        trace = Trace(
            meta,
            result,
            side_base=18,
            set_base=18,
            set_count=2,
            out_base=18,
            out_count=2,
            in_base=18,
            od=1 << 18,
        )
        for tick in range(100):
            trace.step((tick % 4) << 18, drain=True)
        self.assertGreater(trace.edges, 30)
        self.assertGreater(trace.pushes, 8)
        for port in trace.mapping.values():
            self.assertEqual(port["output"], port["input"] + 6)

    def test_full_width_and_fifo_boundaries(self):
        meta, result = one(
            """set x, 9
pull noblock
out isr, 32
push iffull
mov osr, x
out y, 32
mov isr, osr
in y, 32
in x, 32""",
            dict(autopush=True, push_threshold=32),
        )
        trace = Trace(meta, result, autopush=True)
        for t in range(400):
            trace.step(tx=0x8000FFFF if t % 37 == 0 else None, drain=t > 90)
            self.assertEqual(
                (trace.rp.osr, trace.rp.isr, trace.rp.shifted_in, trace.rp.shifted_out),
                (trace.engine.osr, trace.engine.isr, trace.engine.in_count, trace.engine.out_count),
            )
        self.assertGreater(trace.pushes, 50)
        self.assertGreater(trace.pops, 5)
        self.assertIn("autopush", trace.stalls)

    def test_proven_pull_barrier(self):
        for second in ("pull", "pull noblock"):
            with self.subTest(second=second):
                # Keep the original differential trace even for the now
                # categorically excluded nonblocking variant.
                blocked = second == "pull noblock"
                meta, result = one(
                    f"""pull
{second}
mov isr, x
push
mov osr, x
out pins, 3""",
                    dict(autopull=True, out_count=3, out_base=1, initial_dirs=14),
                    force=blocked,
                )
                self.assertEqual(result.verdict, "needs_edits" if blocked else "converted")
                self.assertEqual(result.report["conditions"], [])
                trace = Trace(meta, result, autopull=True, out_count=3, out_base=1, directions=14)
                for t in range(120):
                    trace.step(tx=t if t > 3 else None, drain=True)
                self.assertEqual(trace.pops, 1)
                self.assertGreater(trace.pushes, 10)
                self.assertEqual(trace.visited, set(range(6)))

    def test_initial_set_execution(self):
        meta, result = one("""mov isr, x
in y, 3
push
set pins, 2
% c-sdk {
pio_sm_config c = probe_program_get_default_config(offset);
sm_config_set_set_pins(&c, 3, 2);
pio_sm_init(pio, sm, offset, &c);
pio_sm_exec(pio, sm, pio_encode_set(pio_x, 5));
pio_sm_exec(pio, sm, 0xe047);
pio_sm_exec(pio, sm, pio_encode_set(pio_pins, 1u));
pio_sm_exec(pio, sm, pio_encode_set(pio_pindirs, 3));
pio_sm_set_enabled(pio, sm, true);
%}""")
        self.assertEqual(result.verdict, "unchanged")
        self.assertIn("RESUME", result.report["setup"][-1])
        trace = Trace(meta, result, set_base=3, set_count=2, pins=8, directions=24)
        for instruction in (0xE025, 0xE047, 0xE001, 0xE083):
            trace.rp.exec(instruction)
            trace.rp.tick()
            self.assertIsNone(trace.rp.stall)
        for _ in range(40):
            trace.step(drain=True)
        self.assertEqual(trace.pushes, 10)
        self.assertEqual(trace.visited, set(range(4)))
        self.assertEqual(trace.edges, 1)

    def test_service_counterexamples(self):
        # With joined RX a nonblocking fifth word disappears on Dioscuri.
        # With joined TX a nonblocking fifth read can silently substitute X.
        for join, body in (("rx", "in y, 32\npush noblock"), ("tx", "pull noblock")):
            meta, result = one(body, dict(fifo_join=join), force=True)
            self.assertEqual(result.verdict, "needs_edits")
            rp, engine = pair(meta, result, fifo_join=join)
            if join == "rx":
                for word in range(1, 6):
                    rp.y = engine.y = word
                    for _ in range(2):
                        rp.tick()
                        engine.step()
                self.assertEqual(list(rp.rx), [1, 2, 3, 4, 5])
                self.assertEqual(list(engine.rx), [1, 2, 3, 4])
            else:
                rp.tx.extend(range(1, 6))
                engine.tx.extend(range(1, 5))
                for _ in range(5):
                    rp.tick()
                    engine.step()
                self.assertEqual((rp.osr, engine.osr), (5, 0))
        # A prefetched word stranded in a terminal loop has no matching pop.
        meta, result = one("out x, 32\nstop: jmp stop", dict(autopull=True), force=True)
        self.assertEqual(result.verdict, "needs_edits")
        self.assertIn("unused_refill", {r["code"] for r in result.report["reasons"]})
        rp, engine = pair(meta, result, autopull=True)
        for sm in (rp, engine):
            sm.tx.extend([1, 2])
        for _ in range(10):
            rp.tick()
            engine.step()
        self.assertEqual((rp.x, engine.x), (1, 1))
        self.assertEqual((list(rp.tx), list(engine.tx)), ([], [2]))

    def test_random_programs(self):
        rng = random.Random(0x2212040)
        for case in range(80):
            optional = bool(rng.getrandbits(1))

            def timed(op):
                side = "" if optional and rng.randrange(3) == 0 else f" side {rng.randrange(2)}"
                return f"{op}{side} [{rng.randrange(8 if optional else 16)}]"

            ops = ["pull noblock", "out pins, 2", "set x, 1"]
            for _ in range(12):
                n = rng.choice((1, 2, 8, 17, 31, 32))
                ops.append(
                    rng.choice(
                        [
                            "mov isr, ::x",
                            "mov osr, ~y",
                            "mov pins, isr",
                            "push noblock",
                            "pull ifempty noblock",
                            "set pindirs, 3",
                            f"set pins, {rng.randrange(4)}",
                            "jmp !y, tail",
                            f"in pins, {rng.randrange(1, 3)}",
                            f"in osr, {n}",
                            f"out isr, {n}",
                            f"out y, {n}",
                            "mov y, ~x",
                            "nop",
                        ]
                    )
                )
            ops += ["tail: in x, 32", "push noblock"]
            src = ".side_set 1" + (" opt" if optional else "") + "\n" + "\n".join(map(timed, ops))
            modes = dict(
                in_right=bool(case & 1),
                out_right=bool(case & 2),
                autopush=bool(case & 4),
                push_threshold=rng.randrange(1, 33),
                pull_threshold=rng.randrange(1, 33),
            )
            groups = dict(in_base=7, out_base=7, set_base=7, set_count=2, out_count=2, side_base=8)
            with self.subTest(case=case):
                meta, result = one(src, dict(**groups, **modes, initial_dirs=384))
                trace = Trace(meta, result, **groups, **modes, directions=384)
                for _ in range(400):
                    trace.step(
                        rng.getrandbits(30),
                        rng.getrandbits(32) if rng.random() < 0.15 else None,
                        rng.random() < 0.2,
                    )
                self.assertGreater(trace.pushes, 0)
                self.assertGreater(trace.pops, 0)
                self.assertIn(16, trace.visited)

    def test_mutations(self):
        # Mutate actual encoded images and registers, keeping the RP source
        # and stimulus fixed. Each control must pass first.
        config = dict(side_base=2, initial_dirs=4)
        meta, control = one(
            """.side_set 1
nop side 0 [15]
.wrap_target
nop side 1 [8]
nop side 0 [15]
.wrap""",
            config,
        )
        for mutation in ("short delay", "early wrap"):
            with self.subTest(mutation=mutation):
                bad = copy.deepcopy(control)
                if mutation == "short delay":
                    bad.words[1] -= 1 << 8
                else:
                    bad.report["registers"]["EXECCTRL"] -= 1 << 5

                def run(image):
                    trace = Trace(meta, image, side_base=2, directions=4)
                    for _ in range(130):
                        trace.step()
                    return trace.edges

                self.assertGreater(run(control), 5)
                with self.assertRaises(AssertionError):
                    run(bad)
        for parent in ("mov exec, osr", "out exec, 16"):
            with self.subTest(mutation="kept EXEC delay", parent=parent):
                meta, control = one(
                    f"pull\n{parent} [5]\nset pins, 0",
                    dict(set_base=0, set_count=1, initial_dirs=1),
                    force=True,
                )
                self.assertEqual(control.verdict, "needs_edits")
                self.assertTrue(control.report["forced"])
                bad = copy.deepcopy(control)
                bad.words[1] |= 5 << 8

                def inject(image):
                    trace = Trace(meta, image, set_count=1, directions=1)
                    for _ in range(50):
                        trace.step(tx=0xE001)  # Inject SET PINS, 1
                    return trace.edges

                self.assertGreater(inject(control), 10)
                with self.assertRaises(AssertionError):
                    inject(bad)

    def test_upper_page_and_nonzero_origin(self):
        # 32 mandatory split instructions, including one JMP in the upper page.
        src = ".side_set 1\n" + "nop side 1 [9]\n" * 16 + ".wrap_target\n"
        src += "nop side 0 [10]\nnop side 1 [12]\n" * 7
        src += "set x, 0 side 1 [11]\njmp x-- 16 side 0 [10]"
        meta, result = one(src, dict(initial_dirs=1, side_base=0, entry=16))
        trace = Trace(meta, result, entry=16, directions=1)
        self.assertEqual(len(result.words), 64)
        self.assertEqual(trace.engine.pc, 32)
        for _ in range(600):
            trace.step()
        self.assertEqual(trace.visited, set(range(16, 32)))
        self.assertGreater(trace.edges, 40)
        meta, result = one(
            ".origin 17\nloop: set pins, 1\nset pins, 0\njmp loop",
            dict(set_count=1, set_base=2, initial_dirs=4),
        )
        trace = Trace(meta, result, set_base=2, set_count=1, directions=4)
        for _ in range(40):
            trace.step()
        self.assertEqual(trace.visited, {17, 18, 19})
        self.assertGreater(trace.edges, 20)

    def test_reviewed_unjoined_uart_profiles(self):
        # Separate hypothetical host configurations. Do not count these as
        # runs of the supplied joined-FIFO initializers.
        configs = {
            "uart_rx": dict(fifo_join="none", in_base=4, jmp_pin=4, sm=2, irq_roles={"6": "host"}),
            "uart_rx_mini": dict(fifo_join="none", in_base=4),
        }
        source = (FIXTURES / "uart_rx.pio").read_text()
        golden = json.loads((FIXTURES / "golden/uart_rx.json").read_text())
        for result, meta in zip(converter.convert(source, configs), golden["programs"], strict=True):
            mini = result.name.endswith("mini")
            self.assertEqual(result.verdict, "unchanged" if mini else "converted")
            trace = Trace(
                meta, result, in_base=4, jmp_pin=4, sm=2, autopush=mini, push_threshold=8 if mini else 32
            )
            rng = random.Random(884)
            for frame in range(20):
                data = rng.getrandbits(8)
                bits = [0] + [(data >> bit) & 1 for bit in range(8)] + [frame % 2, 1, 1]
                for bit in bits:
                    for _ in range(8):
                        trace.step(gpio=bit << 4, drain=True)
            self.assertEqual(trace.visited, set(trace.rp.memory))
            self.assertGreater(trace.pushes, 6)
            if not mini:
                self.assertEqual(trace.rp.irq, 64)


class RP2040Tests(unittest.TestCase):
    def test_refill_and_barrier(self):
        sm = StateMachine([0x6001, 0x80A0, 0x6001], out_count=1, autopull=True, pull_threshold=2)
        sm.tick()
        self.assertEqual(sm.pc, 0)
        sm.tx.extend([3, 2])
        sm.tick()
        self.assertEqual((sm.pc, sm.popped, sm.pins), (0, 3, 0))
        sm.tick()
        self.assertEqual((sm.pc, sm.pins, sm.shifted_out), (1, 1, 1))
        sm.tick()
        self.assertEqual((sm.pc, sm.popped, sm.osr), (2, None, 1))
        sm.tick()
        self.assertEqual((sm.pc, sm.popped, sm.osr, sm.shifted_out), (0, 2, 2, 0))
        sm = StateMachine([0xA342], autopull=True)
        sm.tick()
        sm.tx.append(42)
        sm.tick()
        self.assertEqual((sm.delay, sm.popped, sm.osr), (2, 42, 42))

    def test_nested_exec_and_wait(self):
        sm = StateMachine([0xA587, 0xE022])
        sm.osr = 0xA081  # MOV EXEC,X
        sm.x = 0x2281  # WAIT 1 GPIO 1 [2]
        for _ in range(4):
            sm.tick()
        self.assertEqual((sm.pc, sm.injected, sm.delay), (1, 0x2281, 0))
        sm.tick(2)
        self.assertEqual((sm.injected, sm.delay), (None, 2))
        sm.tick()
        sm.tick()
        sm.tick()
        self.assertEqual(sm.x, 2)

    def test_pin_rotation_status_and_join(self):
        sm = StateMachine(
            [0xE003, 0x4002, 0xA025, 0x8020],
            set_base=31,
            set_count=2,
            in_base=31,
            in_right=False,
            status_rx=True,
            status_threshold=1,
            fifo_join="rx",
        )
        sm.tick()
        self.assertEqual(sm.pins, 0x80000001)
        sm.tick(sm.pins)
        self.assertEqual(sm.isr, 3)
        sm.tick()
        self.assertEqual(sm.x, 0xFFFFFFFF)
        for _ in range(32):
            sm.tick()
        self.assertEqual((len(sm.rx), sm.tx_depth, sm.x), (8, 0, 0))

    def test_nonblocking_drop_and_fallback(self):
        sm = StateMachine([0x8080, 0x8000])
        sm.rx.extend(range(4))
        sm.x, sm.isr, sm.shifted_in = 23, 123, 12
        sm.tick()
        self.assertEqual((sm.osr, sm.shifted_out), (23, 0))
        sm.tick()
        self.assertEqual((sm.isr, sm.shifted_in, sm.pushed), (0, 0, None))
        self.assertEqual(list(sm.rx), list(range(4)))
