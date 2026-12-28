"""Conditional equivalence at enabled SM ticks, including complete FIFO streams."""

from collections import Counter, deque
from dataclasses import dataclass, replace
import json
import random
import unittest

from tools import pio_convert
from tools.rp2040_pio_model import StateMachine
from test_pio_convert_behavior import FIXTURES, one, pair


# The source machine is configured independently of the converter's report.
TX = dict(autopull=True, fifo_join="tx")
RX = dict(in_base=2, autopush=True, fifo_join="rx")
SPI = dict(
    autopull=True,
    autopush=True,
    out_right=False,
    in_right=False,
    push_threshold=8,
    pull_threshold=8,
    out_base=2,
    out_count=1,
    side_base=4,
    in_base=3,
    directions=20,
)
PROFILES = {
    "manchester_rx": dict(**RX, jmp_pin=2),
    "differential_manchester_tx": dict(**TX, side_base=2, directions=4),
    "spi_cpha0": SPI,
    "spi_cpha1": SPI,
    "apa102_mini": dict(**TX, out_right=False, out_base=2, out_count=1, side_base=3, directions=12),
    "clocked_input": dict(**RX, in_right=False, push_threshold=8),
    "differential_manchester_rx": dict(**RX, jmp_pin=2),
    "hub75_row": dict(autopull=True, out_base=2, out_count=5, side_base=7, directions=508),
    "manchester_tx": dict(**TX, side_base=2, directions=4, entry=4),
    "nec_receive": dict(**RX, jmp_pin=2),
    "pio_serialiser": dict(**TX, out_base=2, out_count=1, directions=4),
    "resistor_dac_5bit": dict(**TX, out_base=2, out_count=5, directions=124, pull_threshold=5),
    "st7789_lcd": dict(
        **TX, out_base=2, out_count=1, side_base=3, directions=12, out_right=False, pull_threshold=8
    ),
    "uart_rx": dict(in_base=2, jmp_pin=2, fifo_join="rx"),
    "uart_rx_mini": dict(**RX, push_threshold=8),
    "uart_tx": dict(fifo_join="tx", out_base=2, out_count=1, side_base=2, pins=4, directions=4),
    "ws2812": dict(**TX, side_base=2, directions=4, out_right=False, pull_threshold=24),
    "ws2812_parallel": dict(**TX, out_base=2, out_count=4, directions=60),
}
FIFO_STALLS = {"autopull", "autopush", "pull", "push"}


@dataclass(frozen=True)
class Sample:
    outputs: tuple
    irq: int
    acknowledging: bool
    tx: int | None
    rx: int | None
    stall: str | None
    pc: int
    delay: int
    x: int
    y: int
    isr: int
    shifted_in: int
    osr: int
    shifted_out: int


class Stream:
    """One machine, wall clock, input cursor and independent host schedule."""

    def __init__(self, machine, mapping, mode, seed, words):
        self.sm = machine
        self.rp = isinstance(machine, StateMachine)
        self.mapping = mapping
        self.mode = mode
        self.rng = random.Random(seed)
        self.source = deque(words)
        self.wall = self.index = 0
        self.tx_due = self.rx_due = None
        self.popped, self.consumed, self.produced, self.drained = [], [], [], []
        self.pending = None
        self.out_seen = False
        self.sync = deque()
        self.stalls = Counter()
        self.visited = set()

    def service(self):
        sm = self.sm
        # In starved mode wait for real backpressure, then respond after
        # independent random gaps with bursts of varying lengths.
        if self.mode == "fed" or self.tx_due == self.wall:
            space = (sm.tx_depth if self.rp else 4) - len(sm.tx)
            burst = space if self.mode == "fed" else self.rng.randint(1, space)
            for _ in range(min(burst, len(self.source))):
                sm.tx.append(self.source.popleft())
            self.tx_due = None
        if self.mode == "fed" or self.rx_due == self.wall:
            count = len(sm.rx) if self.mode == "fed" else self.rng.randint(1, len(sm.rx))
            for _ in range(count):
                self.drained.append(sm.rx.popleft())
            self.rx_due = None

    def outputs(self):
        sm = self.sm
        dirs = sm.directions if self.rp else sm.directions | 255
        od = 0 if self.rp else sm.open_drain
        result = []
        for pin, port in self.mapping.items():
            if port["output"] is None:
                continue
            index = pin if self.rp else port["output"]
            value, direction, drain = ((bits >> index) & 1 for bits in (sm.pins, dirs, od))
            result.append((value, direction, value & ~drain, direction & ~(drain & value)))
        return tuple(result)

    def rp_tick(self, gpio):
        sm = self.sm
        word = sm.memory[sm.pc] if sm.injected is None else sm.injected
        if sm.delay:
            word = None
        out = word is not None and word >> 13 == 3
        pull = word is not None and word & 0xE080 == 0x8080
        first_out = out and not self.out_seen
        self.out_seen |= out
        sm.tick(gpio)
        if sm.retired is not None:
            self.visited.add(sm.retired)
        # A background pop reserves a real word. Charge it on the first
        # successful OUT or PULL that needs it. One OUT may both use the
        # previous word and cause a new reservation on the very same tick.
        used = None
        if self.pending is not None and (out or pull) and sm.retired is not None:
            used, _ = self.pending
            self.pending = None
        if sm.refilled_from is not None:
            assert self.pending is None and sm.popped is not None
            self.pending = sm.popped, sm.refilled_from
        elif sm.popped is not None:
            assert pull and used is None
            used = sm.popped
        return sm.stall, sm.popped, used, sm.pushed, first_out

    def engine_tick(self, gpio):
        sm = self.sm
        inputs = sum(
            ((gpio >> pin) & 1) << port["input"]
            for pin, port in self.mapping.items()
            if port["input"] is not None
        )

        def sample():
            self.sync.append(inputs)
            return self.sync.popleft()

        while sm.divider_left:
            sm.step(sample())
        head = sm.tx[0] if sm.tx else None
        pc = sm.pc
        sm.step(sample())
        assert sm.running and not sm.fault
        effect = sm.last_attempt[2] if sm.last_attempt else None
        if effect and not effect.stall:
            self.visited.add(pc)
        popped = head if effect and effect.pop_tx else None
        return (effect.stall if effect else None, popped, popped, effect.push_rx if effect else None, False)

    def advance(self, stimulus):
        sm = self.sm
        gpio, clear, set_irq = stimulus(self.index)
        sm.irq = (sm.irq & ~clear) | set_irq
        for _ in range(100):
            self.service()
            self.wall += 1
            stall, pop, used, push, first_out = self.rp_tick(gpio) if self.rp else self.engine_tick(gpio)
            if pop is not None:
                self.popped.append(pop)
            if used is not None:
                self.consumed.append(used)
            if push is not None:
                self.produced.append(push)
            if stall:
                self.stalls[stall] += 1
            if stall not in FIFO_STALLS:
                break
            assert used is None and push is None
            if self.mode == "fed":
                assert self.rp and first_out and stall == "autopull" and pop is not None, (
                    "unexpected fed stall"
                )
            elif stall in ("pull", "autopull"):
                if self.tx_due is None and self.source and pop is None:
                    self.tx_due = self.wall + self.rng.randrange(12)
            elif self.rx_due is None:
                self.rx_due = self.wall + self.rng.randrange(12)
        else:
            raise AssertionError("FIFO did not unblock")
        self.index += 1
        if self.rp:
            osr, count = self.pending[1] if self.pending else (sm.osr, sm.shifted_out)
            delay, shifted, ack = sm.delay, sm.shifted_in, sm.ack is not None
        else:
            osr, count = sm.osr, sm.out_count
            delay, shifted, ack = sm.delay_left, sm.in_count, sm.irq_waiting
        return Sample(
            self.outputs(),
            sm.irq,
            ack,
            used,
            push,
            stall,
            sm.pc,
            delay,
            sm.x,
            sm.y,
            sm.isr,
            shifted,
            osr,
            count,
        )

    def complete(self, words):
        assert self.pending is None and not self.source and not self.sm.tx
        assert self.popped == self.consumed == words, "incomplete physical TX stream"
        assert self.drained + list(self.sm.rx) == self.produced, "incomplete physical RX stream"
        skipped = sum(self.stalls[reason] for reason in FIFO_STALLS)
        assert self.wall == self.index + skipped
        if self.mode == "fed":
            assert skipped <= int(self.rp) and skipped == self.stalls["autopull"]
        else:
            assert skipped > 0, "starved trace never stalled on a FIFO"


def compare(meta, result, profile, mode, words, stimulus, seed=123, *, stop_at_wrap=False):
    rp, engine = pair(meta, result, **profile)
    if result.name in ("manchester_rx", "differential_manchester_rx"):
        for instruction in (0xE021, 0xE040):
            rp.exec(instruction)
            rp.tick()
    if result.name == "manchester_rx":
        rp.exec(0x22A0)  # WAIT 1 PIN 0 [2]
    if result.name == "differential_manchester_tx":
        rp.exec(0x80A0)  # PULL BLOCK
    prefix = int(rp.injected is not None)
    a = Stream(rp, result.report["pin_map"], mode, seed, words)
    b = Stream(engine, result.report["pin_map"], mode, seed + 1, words)
    if any(item["code"] == "input_timing" for item in result.report["conditions"]):
        # Even the service stress test uses a real two-clock pipeline.
        # Inputs here stay stable for a whole cell. Edge response and the
        # two sides of the limit are checked separately by the SPI slave.
        engine.divider = 2
        b.sync.extend((0, 0))
    previous = a.outputs()
    assert previous == b.outputs()
    edges = flags = 0
    for tick in range(40000):
        left = a.advance(stimulus)
        right = b.advance(stimulus)
        if prefix:
            assert right.pc == (0 if rp.injected is not None else left.pc + 1)
            right = replace(right, pc=left.pc)
        assert left == right, ("tick mismatch", tick, left, right)
        edges += left.outputs != previous
        flags |= left.irq
        previous = left.outputs
        if words:
            if len(a.consumed) == len(words) and (not stop_at_wrap or rp.pc == 0 and not rp.delay):
                break
        elif len(a.produced) >= 16:
            break
    else:
        raise AssertionError("no progress")
    assert a.popped == b.popped and a.produced == b.produced
    for stream in (a, b):
        stream.complete(words)
        expected = set(rp.memory) if stream.rp else set(range(len(result.words)))
        assert stream.visited == expected, (stream.visited, expected)
    assert a.index == b.index
    if mode == "fed":
        assert a.wall - b.wall in (0, 1)
    if words:
        assert edges > 5
    else:
        assert len(set(a.produced)) > 1
    if result.name == "uart_rx":
        assert flags == 16
    return a, b


def compare_lowered(meta, result, profile, mode, words, stimulus, seed=123, *, preload=(0, 0)):
    """Use the same two physical stream monitors across length-changing rewrites.

    Compare the logical PC at each source boundary. B postpones one register
    operation and its exact TX event by one tick. D pre-decrements the counter
    only during the final two delay ticks of its predecessor.
    """
    rp, engine = pair(meta, result, **profile)
    rp.x, rp.y = preload
    a = Stream(rp, result.report["pin_map"], mode, seed, words)
    b = Stream(engine, result.report["pin_map"], mode, seed + 1, words)
    assert a.outputs() == b.outputs()
    rows = result.report["sideset"]["lines"]
    layout = result.report["layout"]
    if result.report.get("startup", {}).get("kind") == "jmp":
        before = (b.outputs(), engine.x, engine.y, engine.irq)
        assert b.engine_tick(0) == (None, None, None, None, False)
        assert before == (b.outputs(), engine.x, engine.y, engine.irq)
        assert engine.pc == result.report["startup"]["entry"]
        rows = rows[1:]
    moved = {pc for pc, row in enumerate(rows) if "B" in row["bits"].values()}
    loops = {pc for pc, row in enumerate(rows) if "D" in row["bits"].values()}
    deferred = None
    registers = (rp.x, rp.y, rp.isr, rp.shifted_in, rp.osr, rp.shifted_out)
    previous = a.outputs()
    changes = 0
    for tick in range(100000):
        pc, delay = rp.pc, rp.delay
        left = a.advance(stimulus)
        right = b.advance(stimulus)
        assert (left.outputs, left.irq, left.acknowledging, left.rx, left.stall) == (
            right.outputs,
            right.irq,
            right.acknowledging,
            right.rx,
            right.stall,
        ), ("signal mismatch", tick, left, right)
        changes += previous != left.outputs
        previous = left.outputs
        later = rp.retired in moved
        if later:
            assert not delay and deferred is None
        if deferred is not None:
            assert delay and left.tx is None
            expected_tx = deferred
        elif later and left.tx is not None:
            assert rp.memory[pc] >> 13 in (3, 4)  # Only OUT and PULL can move TX consumption.
            expected_tx = None
        else:
            expected_tx = left.tx
        assert right.tx == expected_tx, ("TX timing", tick, left, right)
        deferred = left.tx if later else None
        current = (left.x, left.y, left.isr, left.shifted_in, left.osr, left.shifted_out)
        expected = list(registers if later else current)
        if pc in loops and delay in (1, 2):
            counter = 0 if rp.memory[pc] >> 5 & 7 == 2 else 1
            expected[counter] = (expected[counter] - 1) & 0xFFFFFFFF
        assert tuple(expected) == (
            right.x,
            right.y,
            right.isr,
            right.shifted_in,
            right.osr,
            right.shifted_out,
        ), ("register mismatch", tick, left, right)
        registers = current
        if not rp.delay:
            assert not engine.delay_left and layout["source_lines"][engine.pc] == rows[rp.pc]["line"], (
                "source boundary",
                tick,
                left,
                right,
            )
            if len(a.consumed) == len(words) and rp.pc == profile.get("entry", 0):
                break
    else:
        raise AssertionError("did not return to entry after consuming the stream")
    assert deferred is None and a.produced == b.produced and a.popped == b.popped
    a.complete(words)
    b.complete(words)
    assert a.visited == set(rp.memory) and b.visited == set(range(len(result.words)))
    assert changes > 5
    return a, b


def fixture_inputs(name, seed):
    rng = random.Random(seed)
    if name == "manchester_rx":
        samples = [0] * (9 if seed else 0)
        for bit in range(600):
            high = bit == 0 or (rng.getrandbits(1) if seed else bit % 3)
            samples.extend(([4] * 6 + [0] * 6) if high else ([0] * 6 + [4] * 6))
    elif name.startswith("spi_cpha"):
        samples = [rng.getrandbits(1) << 3 for _ in range(160)]
        samples = [value for value in samples for _ in range(4)]
    elif name.startswith("uart_rx"):
        # Include good frames, bad stops, and idle high waits.
        samples = []
        for frame in range(70):
            data = rng.getrandbits(8) if seed else 17 * frame
            bits = [0] + [(data >> bit) & 1 for bit in range(8)] + [frame % 2, 1, 1]
            samples.extend(bit << 2 for bit in bits for _ in range(8))
    elif name == "nec_receive":
        # The initial long burst takes the reset path, followed by data.
        samples = [0] * 80 + [4] * 24
        for bit in range(650):
            samples.extend([0] * 10 + [4] * (30 if (rng.getrandbits(1) if seed else bit % 3) else 10))
    elif name == "clocked_input" and not seed:
        samples = [((t // 3 % 2) << 3) | ((t // 17 % 2) << 2) for t in range(2000)]
    elif name == "differential_manchester_rx" and not seed:
        samples = [((t // 9 + t // 23) % 2) << 2 for t in range(20000)]
    else:
        samples = [rng.getrandbits(30) for _ in range(16000)]
    return lambda t: (samples[t], 16 if t % 101 == 0 else 0, 0)


class ServiceTests(unittest.TestCase):
    def test_conditional_fixtures(self):
        checked = set()
        for path in sorted(FIXTURES.glob("*.pio")):
            golden = json.loads((FIXTURES / "golden" / (path.stem + ".json")).read_text())
            for meta, result in zip(golden["programs"], pio_convert.convert_file(path), strict=True):
                if result.verdict not in ("unchanged", "converted") or not result.report["conditions"]:
                    continue
                name = result.name
                checked.add(name)
                profile = PROFILES[name]
                tx = profile.get("fifo_join") == "tx" or profile.get("autopull", False)
                expected = ["tx_service" if tx else "rx_service"]
                if name.startswith("spi_cpha"):
                    expected.append("input_timing")
                if name == "uart_rx":
                    expected.append("irq_service")
                self.assertEqual([c["code"] for c in result.report["conditions"]], expected)
                for seed in (0, 0x2040, 0xD105):
                    rng = random.Random(seed)
                    data = [rng.getrandbits(32) if seed else 0x12345678 ^ (i * 0x11111111) for i in range(16)]
                    for mode in ("fed", "starved"):
                        with self.subTest(program=name, mode=mode, seed=seed):
                            if name == "hub75_row":
                                counts = [0, 1, 4095] + [w % 63 for w in data]
                                rows = [(x << 5) | (w & 31) for x, w in zip(counts, data)]
                                compare_lowered(
                                    meta, result, profile, mode, rows, fixture_inputs(name, seed), seed
                                )
                                continue
                            compare(
                                meta,
                                result,
                                profile,
                                mode,
                                data if tx else [],
                                fixture_inputs(name, seed),
                                seed,
                            )
        self.assertEqual(checked, set(PROFILES))

    def test_wait_and_irq_ticks_are_retained(self):
        profile = dict(autopull=True, autopush=True, out_base=2, out_count=2)
        meta, result = one(
            """wait 1 gpio 7
irq wait 2 [3]
wait 1 irq 3
out x, 32
mov pins, x
in x, 32""",
            dict(**profile, initial_dirs=12),
        )
        rng = random.Random(545)
        data = [rng.getrandbits(32) for _ in range(20)]

        def stimulus(t):
            return (128 if t % 5 == 0 else 0, 12 if t % 7 == 0 else 8, 8 if t % 11 == 0 else 0)

        for mode in ("fed", "starved"):
            a, b = compare(
                meta, result, dict(**profile, directions=12), mode, data, stimulus, stop_at_wrap=True
            )
            for reason in ("gpio", "irq_ack", "wait_irq"):
                self.assertGreater(a.stalls[reason], 0)
                self.assertEqual(a.stalls[reason], b.stalls[reason])
            if mode == "fed":
                self.assertEqual(a.stalls["autopull"], 0)

    def test_random_automatic_transfers(self):
        rng = random.Random(0xC0DE2040)
        accepted = 0
        for case in range(256):
            config = dict(
                out_base=2,
                out_count=3,
                side_base=5,
                in_base=6,
                autopull=True,
                autopush=True,
                out_right=bool(rng.getrandbits(1)),
                in_right=bool(rng.getrandbits(1)),
                pull_threshold=rng.randint(1, 32),
                push_threshold=rng.randint(1, 32),
            )
            ops = []
            if case % 3 == 1:
                ops += ["pull", "pull ifempty"]
            elif case % 3 == 2:
                ops += ["set y, 3", "nop"]
            ops += [f"out x, {rng.randint(1, 32)}", "mov pins, x"]
            for _ in range(rng.randrange(1, 5)):
                ops.append(
                    rng.choice(
                        [
                            "mov y, !x",
                            "in pins, 1",
                            "in x, 7",
                            "in y, 19",
                            "mov y, ::x",
                            "set y, 27",
                            "in null, 2",
                            "nop",
                        ]
                    )
                )
            ops += ["in x, 32"]
            if case % 8 == 0:
                ops.append(rng.choice(["mov x, osr", "in osr, 1", "pull noblock"]))
            source = ".program probe\n.side_set 1\n" + "\n".join(
                f"{op} side {rng.randrange(2)} [{rng.randrange(8)}]" for op in ops
            )
            (result,) = pio_convert.convert(source, {"probe": dict(**config, initial_dirs=60)})
            with self.subTest(case=case):
                if case % 8 == 0:
                    self.assertEqual(result.verdict, "needs_edits")
                    continue
                self.assertIn(result.verdict, ("unchanged", "converted"))
                self.assertEqual([item["code"] for item in result.report["conditions"]], ["tx_service"])
                self.assertTrue(result.report["registers"]["SHIFTCTRL"] & 4)
                accepted += 1
                (meta,) = pio_convert.parse(source)["programs"]
                data = [rng.getrandbits(32) for _ in range(16)]
                samples = [rng.getrandbits(12) for _ in range(40000)]
                for mode in ("fed", "starved"):
                    a, b = compare(
                        meta,
                        result,
                        dict(**config, directions=60),
                        mode,
                        data,
                        lambda t: (samples[t], 0, 0),
                        case,
                        stop_at_wrap=True,
                    )
                    self.assertGreaterEqual(len(a.produced), 16)
                    if mode == "starved":
                        for stream in (a, b):
                            self.assertGreater(stream.stalls["autopush"], 0)
                            self.assertGreater(stream.stalls["pull"] + stream.stalls["autopull"], 0)
        self.assertGreaterEqual(accepted, 224)

    def test_mutations_both_modes(self):
        from unittest.mock import patch
        from tools.pio_reference import Engine

        config = dict(out_base=2, out_count=3, autopull=True, autopush=True)
        meta, result = one("out x, 32\nmov pins, x\nin x, 32", dict(**config, initial_dirs=28))
        data = list(range(1, 17))
        original = Engine.step
        for mode in ("fed", "starved"):

            def run():
                return compare(
                    meta,
                    result,
                    dict(**config, directions=28),
                    mode,
                    data,
                    lambda t: (0, 0, 0),
                    stop_at_wrap=True,
                )

            a, b = run()
            self.assertEqual(a.produced, data)
            if mode == "fed":
                self.assertEqual((a.stalls["autopull"], b.stalls["autopull"]), (1, 0))
            with self.subTest(mode=mode, mutation="extra delay"):
                with patch.object(result, "words", [result.words[0] | 0x100, *result.words[1:]]):
                    with self.assertRaisesRegex(AssertionError, "tick mismatch"):
                        run()
            for error in ("lost", "swapped"):
                # Corrupt the actual queue *after* push signaling. Equality of
                # the tick events alone would miss both of these faults.
                def bad_step(engine, *args, **kwargs):
                    original(engine, *args, **kwargs)
                    pushed = engine.last_attempt[2].push_rx if engine.last_attempt else None
                    if error == "lost" and pushed == 2:
                        engine.rx.pop()
                    if error == "swapped" and pushed in (2, 3):
                        engine.rx[-1] = 5 - pushed

                with self.subTest(mode=mode, mutation=error), patch.object(Engine, "step", bad_step):
                    with self.assertRaisesRegex(AssertionError, "incomplete physical RX stream"):
                        run()
