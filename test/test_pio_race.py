"""The race engine behind web/: it must agree with the converter's verdicts and catch real differences."""

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "web")]

from examples import EXAMPLES  # noqa: E402
from tools.pio_race import RUNS, RaceError, programs, race, race_json, tx_words  # noqa: E402

FIXTURES = ROOT / "test/fixtures/pico_examples"
SQUARE = ".program sq\nset pins, 1 [3]\nset pins, 0 [3]\n"


def fixtures():
    for file in sorted(FIXTURES.glob("*.pio")):
        text = file.read_text()
        for name in programs(text):
            yield text, name


class Race(unittest.TestCase):
    def test_every_runs_verdict_matches(self):
        """No program the converter vouches for may differ, with the host keeping up or falling behind."""
        count = 0
        for text, name in fixtures():
            for host_mode in ("fed", "slow"):
                with self.subTest(program=name, host=host_mode):
                    r = race(text, name, host_mode=host_mode)
                    if not r["runs"]:
                        continue
                    count += 1
                    self.assertTrue(r["raced"])
                    self.assertIsNone(r["trace"]["stop"])
                    self.assertEqual(r["trace"]["mismatches"], [])
        self.assertGreater(count, 50)

    def test_pasted_files_need_no_settings(self):
        """Unmodified official examples get a verdict and a trace without any settings."""
        for text, name in fixtures():
            with self.subTest(program=name):
                r = race(text, name, ticks=200)
                self.assertIsNotNone(r["trace"])
                self.assertTrue(r["runs"] or any(x["severity"] in ("needs_edits", "cannot_run") for x in r["reasons"]))

    def test_injected_faults_are_caught(self):
        for example in EXAMPLES:
            text = (FIXTURES / example["file"]).read_text()
            good = race(text, example["program"], example["settings"], **example["stim"])
            if not good["runs"]:
                continue
            caught = []
            for fault in range(len(good["words"])):
                bad = race(text, example["program"], example["settings"], **example["stim"], fault=fault)
                caught.append(bool(bad["trace"]["mismatches"]))
            with self.subTest(example=example["id"]):
                self.assertTrue(any(caught))
                self.assertGreaterEqual(sum(caught), len(caught) / 2)

    def test_fault_position(self):
        self.assertEqual(race(SQUARE)["trace"]["mismatches"], [])
        r = race(SQUARE, fault=0)["trace"]
        self.assertEqual((r["fault_ticks"], r["mismatches"][0]), (1, [4, ["GPIO 2"]]))

    def test_real_difference(self):
        """!OSRE is visible to the program, so the converter refuses it and the race shows why."""
        r = race((FIXTURES / "spi.pio").read_text(), "spi_cpha0_cs", dict(params=dict(n_bits=8, cpol=False, cpha=False)))
        self.assertEqual(r["verdict"], "needs_edits")
        self.assertTrue(r["trace"]["mismatches"])

    def test_examples(self):
        for example in EXAMPLES:
            with self.subTest(example=example["id"]):
                r = race((FIXTURES / example["file"]).read_text(), example["program"], example["settings"], **example["stim"])
                self.assertEqual(r["verdict"] == "needs_edits", example["id"] == "spi-cs")
                self.assertEqual(bool(r["trace"]["mismatches"]), example["id"] == "spi-cs")
                self.assertTrue(r["trace"]["edges"] or r["trace"]["rx_a"])

    def test_unaligned_clock_shows_the_first_refill(self):
        """With FIFO waits not lined up, the RP2040's one extra autopull tick is a visible offset."""
        text = ".program p\n.side_set 1\n.out 1 right auto 32\nout pins, 1 side 0\nnop side 1\n"
        self.assertEqual(race(text, tx="0x5A5A5A5A")["trace"]["mismatches"], [])
        self.assertTrue(race(text, tx="0x5A5A5A5A", align=False)["trace"]["mismatches"])

    def test_cannot_run_shows_rp2040_alone(self):
        r = race(".program p\nout pins, 16\n", None, dict(out_base=0, out_count=16, autopull=True, initial_dirs=0xFFFF))
        self.assertEqual((r["verdict"], r["raced"], r["trace"]["b"]), ("cannot_run", False, None))
        self.assertGreater(r["trace"]["edges"], 0)

    def test_given_settings_win_and_assumptions_are_listed(self):
        r = race(SQUARE, None, dict(set_base=7))
        self.assertEqual(r["settings"]["set_base"], 7)
        self.assertNotIn("set_base", r["assumed"])
        self.assertIn("set_count", r["assumed"])

    def test_errors_are_messages(self):
        for text in ("", "hello", ".program p\nset pinz, 1\n", ".program p\nset pins, 99999\n", "x" * 70000):
            with self.subTest(text=text[:30]):
                reply = json.loads(race_json(json.dumps(dict(text=text))))
                self.assertFalse(reply["ok"])
                self.assertNotIn("Traceback", reply["error"])
        for words in ("bogus", "0x1FFFFFFFF", ","):
            with self.assertRaises(RaceError):
                tx_words(words, {})
        self.assertEqual(tx_words("0x55, 7, 'hi'", {}), [0x55, 7, 104, 105])


if __name__ == "__main__":
    unittest.main()
