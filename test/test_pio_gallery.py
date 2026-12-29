"""The public gallery's review step: what an approved GitHub issue may and may not become."""

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "web")]

from build import MODULES  # noqa: E402

spec = importlib.util.spec_from_file_location("gallery", ROOT / "web/host/gallery.py")
gallery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gallery)

SQUARE = ".program sq\nset pins, 1 [3]\nset pins, 0 [3]"
DETAILS = dict(title="Square", by="Ada", about="Look", link="", license="MIT", program="sq", settings={},
               stimulus=dict(tx="auto", inputs="auto", period=8, host_mode="fed", ticks=500, align=True))  # fmt: skip


def body(source=SQUARE, details=DETAILS, extra="", fence="```"):
    return (f"{gallery.INTRO}\n\n### Program\n\n{fence}pio\n{source}\n{fence}\n\n{extra}"
            f"### Details\n\n```json\n{json.dumps(details, indent=1)}\n```").replace("\n", "\r\n")  # fmt: skip


def event(text, action="labeled", number=7):
    user = dict(login="visitor")
    return dict(action=action, issue=dict(number=number, body=text, user=user, created_at="2026-12-29T00:00:00Z"))


class GalleryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        gallery.ENTRIES, gallery.SITE = Path(folder.name) / "gallery", Path(folder.name) / "site"
        gallery.SITE.mkdir()
        modules = {n: (ROOT / "tools" / n).read_text() for n in MODULES}
        (gallery.SITE / "python.json").write_text(json.dumps(modules))

    def published(self):
        gallery.collect("someone/page")
        return json.loads((gallery.SITE / "gallery.json").read_text())["entries"]

    def test_approve_then_remove(self):
        changed, _ = gallery.review(event(body()))
        self.assertTrue(changed)
        entry = self.published()["issue000007"]
        self.assertEqual((entry["source"], entry["by"], entry["title"]), (SQUARE, "Ada (@visitor)", "Square"))
        self.assertEqual((entry["result"]["bad"], entry["result"]["ticks"]), (0, 500))
        self.assertIn("1", entry["result"]["thumb"][0][0])
        self.assertTrue(gallery.review(event("edited since", "unlabeled"))[0])
        self.assertEqual(self.published(), {})
        self.assertFalse(gallery.review(event("", "deleted"))[0])

    def test_input_only_program_is_still_a_match(self):
        source = ".program rx\nin pins, 1 [3]\npush"
        gallery.review(event(body(source, {**DETAILS, "program": "rx"})))
        result = self.published()["issue000007"]["result"]
        self.assertEqual(result["bad"], 0)
        self.assertEqual(result["thumb"][0][1], "")

    def test_source_keeps_its_own_fences_and_headings(self):
        source = SQUARE + "\n; ```\n### Details\n; ```"
        self.assertEqual(gallery.parse(body(source, fence="````"))["source"], source)

    def test_host_files(self):
        entry = gallery.parse(body(extra="### File setup.c\n\n```c\nint x;\n```\n\n"))
        self.assertEqual(entry["host"], {"setup.c": "int x;"})

    def test_refused(self):
        hidden = "<!--\n### File hidden.c\n\n```c\nint x;\n```\n-->\n\n"
        cases = dict(
            empty=None, prose="please add me", hidden=body(extra=hidden), twice=body() + "\n\n" + body(),
            link=body(details={**DETAILS, "link": "javascript:alert(1)"}),
            title=body(details={**DETAILS, "title": "x" * 81}), kind=body(details={**DETAILS, "title": ["x"]}),
            stimulus=body(details={**DETAILS, "stimulus": dict(fault=1)}), syntax=body(".program a\nset pinz, 1"),
            unknown=body(extra="### Other\n\n```\nx\n```\n\n"),
        )  # fmt: skip
        for name, text in cases.items():
            with self.subTest(name):
                changed, reply = gallery.review(event(text))
                self.assertFalse(changed)
                self.assertIn("could not be added", reply)
        self.assertEqual(self.published(), {})


if __name__ == "__main__":
    unittest.main()
