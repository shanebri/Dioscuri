#!/usr/bin/env python3
"""Run the converter over the batch and write results.json.

Usage, from the repository root:
    python3 test/pio_batch/fetch.py SOURCES
    python3 test/pio_batch/run.py SOURCES OUT

Three passes over the same 50 programs:
  alone     the upstream file only
  settings  plus the host settings in config.py
  no_c      plus the settings, with the file's C blocks removed. This shows what
            stops a program once the converter's limited C reader is out of the
            way. It trusts config.py for everything those blocks did.
"""

import collections
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]

from config import CFG  # noqa: E402
from tools.pio_convert import convert  # noqa: E402

RUNS = ("unchanged", "converted")
PASSES = ("alone", "settings", "no_c")


def strip_c(text):
    return re.sub(r"(?ms)^[ \t]*%\s*c-sdk\s*\{.*?^[ \t]*%\}", "", text)


def one(path, name, number, mode):
    text = path.read_text(errors="replace")
    if mode == "no_c":
        text = strip_c(text)
    config = {}
    if mode != "alone":
        entry = dict(CFG[number][1])
        if mode == "no_c":
            entry.pop("params", None)
        config = {name: entry}
    return {r.name: r for r in convert(text, config)}[name]


def summary(result):
    reasons = [r for r in result.report.get("reasons", []) if r.get("severity") in ("needs_edits", "cannot_run")]
    return dict(
        verdict=result.verdict,
        conditions=sorted({c["code"] for c in result.report.get("conditions", [])}),
        reasons=sorted({r["code"] for r in reasons}),
        first=reasons[0]["message"] if reasons else None,
        words=len(result.words) if result.words else None,
        missing=result.report.get("missing_params") or [],
    )


def main(sources, out):
    sources, out = Path(sources), Path(out)
    out.mkdir(parents=True)
    manifest = json.loads((HERE / "manifest.json").read_text())
    rows = []
    for program in manifest["programs"]:
        number, name = program["id"], program["program"]
        path = sources / program["repo"] / program["file"]
        row = dict(id=number, repo=program["repo"], program=name)
        for mode in PASSES:
            try:
                result = one(path, name, number, mode)
                row[mode] = summary(result)
                if mode != "alone" and result.verdict in RUNS:
                    result.write(out / f"{number:02d}-{mode}")
            except Exception as error:  # a converter crash is a finding
                row[mode] = dict(verdict="error", first=f"{type(error).__name__}: {error}", reasons=["crash"])
        rows.append(row)
    (out / "results.json").write_text(json.dumps(rows, indent=1) + "\n")
    for mode in PASSES:
        count = collections.Counter(r[mode]["verdict"] for r in rows)
        print(mode, dict(count))


if __name__ == "__main__":
    main(*sys.argv[1:])
