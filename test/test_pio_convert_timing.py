"""Bypassed source inputs vs a two-clock synchronizer. Exercise both guard bands."""

from collections import deque
import copy
import json
import unittest

from tools import pio_convert
from test_pio_convert_behavior import FIXTURES, pair
from test_pio_convert_service import SPI
from test_pio_convert_rtl import SpiSlave


def timed(source, **extra):
    cfg = dict(set_base=2, set_count=1, initial_dirs=4, in_base=4, sync_bypass=True)
    if "set pins" not in source:
        cfg["initial_dirs"] = 0
    cfg.update(extra)
    return pio_convert.convert(".program t\n" + source, {"t": cfg})[0]


def condition(r):
    assert r.verdict in ("unchanged", "converted"), r.report
    return next(c for c in r.report["conditions"] if c["code"] == "input_timing")


def spi(mode, d):
    name = f"spi_cpha{mode & 1}"
    profiles = json.loads((FIXTURES / "config/spi.json").read_text())
    profiles[name]["params"]["cpol"] = bool(mode >> 1)
    profiles[name]["sm_hz"] = 50_000_000 / d
    r = pio_convert.convert((FIXTURES / "spi.pio").read_text(), profiles)[mode & 1]
    return r


def transfer(r, mode, d, late, *, expect_good=False):
    slave = SpiSlave(mode, d, late)
    meta = json.loads((FIXTURES / "golden/spi.json").read_text())["programs"][mode & 1]
    rp, engine = pair(meta, r, **SPI)
    ports = r.report["pin_map"]

    def output(pin):
        return engine.pins >> ports[pin]["output"] & 1

    assert output(4) == slave.idle, "initial SCK"
    for sm in (rp, engine):
        sm.tx.extend(w << 24 for w in slave.tx)
    # The very first OUT is the only extra SM tick. SCK stays idle.
    rp.tick(slave.miso << 3)
    assert rp.stall == "autopull" and rp.popped == slave.tx[0] << 24
    assert rp.pins == 0
    history = deque([slave.miso] * 2)
    for t in range(64 * d):
        miso = slave.drive(t)
        history.append(miso)
        engine.step(history.popleft() << ports[3]["input"])
        if t % d == 0:
            rp.tick(miso << 3)
            assert not rp.stall
        assert (output(4), output(2)) == ((rp.pins >> 4 & 1) ^ slave.idle, rp.pins >> 2 & 1)
        assert not engine.fault and engine.running and rp.irq == engine.irq == 0
        assert len(rp.rx) == len(engine.rx)
        if not late or expect_good:
            assert (rp.isr, rp.shifted_in, rp.rx) == (engine.isr, engine.in_count, engine.rx), (
                "sampled previous bit"
            )
        slave.observe(t, output(4), output(2))
    assert tuple(rp.rx) == slave.rx
    assert not rp.tx and not engine.tx
    slave.verify(engine.rx)


class Timing(unittest.TestCase):
    def test_slave_latency(self):
        for mode in range(4):
            for d in (2, 4, 5, 10):
                r = spi(mode, d)
                with self.subTest(mode=mode, d=d):
                    timing = condition(r)
                    self.assertEqual((timing["N"], timing["D"], timing["limit_ns"]), (2, d, (2 * d - 2) * 20))
                    self.assertEqual(timing["line"], 42 if mode & 1 else 32)
                    for late in (False, True):
                        transfer(r, mode, d, late)

    def test_mutations(self):
        r = spi(3, 2)
        broken = copy.deepcopy(r)
        broken.report["registers"]["PINS"] ^= 1 << r.report["pin_map"][4]["output"]
        with self.assertRaisesRegex(AssertionError, "initial SCK"):
            transfer(broken, 3, 2, False)
        # A spurious extra tick of budget would admit this demonstrably bad device.
        timing = condition(r)
        timing["N"] += 1
        self.assertGreaterEqual((timing["N"] * 2 - 2) * 20, 60)
        with self.assertRaisesRegex(AssertionError, "sampled previous bit"):
            transfer(r, 3, 2, True, expect_good=True)

    def test_minimum_over_cfg(self):
        paths = [
            ("set pins, 1 [4]\nset pins, 1\nin pins,1", 6),
            ("set pins, 1 [2]\nwait 1 gpio 8 [1]\nin pins, 1", 5),
            ("set pins, 1 [2]\njmp !x read\nset pins, 0\nread: in pins,1", 1),
            ("set pins, 1 [6]\n.wrap_target\nin pins,1\nset pins,0 [1]\n.wrap", 2),
            ("set pins, 1 [4]\nin pins,1\nset pins,0\nin pins,1", 1),
        ]
        for body, n in paths:
            with self.subTest(body=body):
                result = timed(body, sync_mask=16)
                timing = condition(result)
                self.assertEqual((timing["N"], timing["D"], timing["limit_ns"]), (n, None, None))
                self.assertEqual(timing["min_divider"], 2 // n + 1)
                self.assertIn("D - 2", timing["message"])
        r = timed(".side_set 1\nnop side 1 [9]\nin pins,1 side 0", side_base=2, initial_dirs=4)
        self.assertEqual(condition(r)["N"], 10)

    def test_refusals_and_limits(self):
        for body in (
            "in pins, 1\nset pins, 1",
            "set pins,0\nin pins,1",
            "jmp !y read\nset pins,1\nread: in pins,1",
            "wait 0 pin 0",
            "wait 1 gpio 4",
            "jmp pin 0",
            "set pins,1\nmov x,pins",
        ):
            with self.subTest(body=body):
                r = timed(body, jmp_pin=4)
                self.assertEqual(r.verdict, "needs_edits")
                self.assertFalse(r.report["conditions"])
        for delay, max_hz in ((0, "50000000/3"), (1, "25000000")):
            r = timed(f"set pins,1 [{delay}]\nin pins,1", sm_hz=50_000_000)
            self.assertEqual(r.verdict, "needs_edits")
            self.assertIn(max_hz, str(r.report["reasons"]))
        self.assertEqual(condition(timed("set pins,1 [2]\nin pins,1", sm_hz=50_000_000))["limit_ns"], 20)
        self.assertEqual(spi(0, 1).verdict, "needs_edits")

    def test_mask(self):
        for body in ("wait 1 gpio 5", "wait 0 pin 1", "jmp pin 0", "in pins, 1"):
            r = timed(body, sync_mask=64, jmp_pin=5)
            self.assertEqual(r.verdict, "unchanged", r.report)
            self.assertFalse(r.report["conditions"])
        for mask, expected in (
            ("1u << 5", "unchanged"),
            ("unknown", "needs_edits"),
            ("1u << 4", "needs_edits"),
        ):
            source = (
                ".program t\nwait 1 gpio 4\n% c-sdk {\npio_set_input_sync_bypass_with_mask(pio, "
                + mask
                + ", "
                + mask
                + ");\n%}"
            )
            r = pio_convert.convert(source)[0]
            self.assertEqual(r.verdict, expected, r.report)
        self.assertEqual(timed("in pins,3", sync_mask=64).verdict, "needs_edits")

    def test_startup_and_register_mask(self):
        for mask in ("1u << 4", "1u << 3", "unknown"):
            source = (
                ".program t\nnop\n% c-sdk {\npio->input_sync_bypass |= " + mask + ";\n"
                "pio_sm_init(pio,sm,0,&c);\npio_sm_exec(pio,sm,pio_encode_wait_gpio(1,4));\n%}"
            )
            r = pio_convert.convert(source)[0]
            self.assertEqual(r.verdict, "converted" if mask == "1u << 3" else "needs_edits", r.report)
            if r.verdict == "needs_edits":
                self.assertIn("sync", [i["code"] for i in r.report["reasons"]])
        r = timed("mov pins,null\nin pins,1", out_base=2, out_count=1, initial_dirs=4)
        self.assertEqual(r.verdict, "needs_edits")
        r = timed("set pins,1\nset pindirs,0\nin pins,1")
        self.assertEqual(r.verdict, "needs_edits")
