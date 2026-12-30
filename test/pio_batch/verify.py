#!/usr/bin/env python3
"""Compare every program that "runs" against the RP2040 model, tick by tick.

Usage, from the repository root:
    python3 test/pio_batch/verify.py SOURCES

The RP2040 side is built from the upstream words and config.py, not from the
converter's registers. Inputs are random levels held for random spans.
Programs without a condition are compared on every tick, FIFO stalls included,
with random host traffic. Programs with a FIFO condition are compared with the
host keeping up ("fed") and falling behind ("starved").
"""

import json
from pathlib import Path
import random
import sys
import traceback

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE), str(HERE.parent)]

import run  # noqa: E402
from config import CFG  # noqa: E402
from test_pio_convert_behavior import Trace, pair  # noqa: E402
from test_pio_convert_service import Stream  # noqa: E402
from tools import pio_convert as converter  # noqa: E402

RP_KEYS = (
    "out_base out_count set_base set_count side_base in_base jmp_pin in_right out_right "
    "autopush autopull push_threshold pull_threshold fifo_join entry"
).split()
TICKS = 40000
# A second round with small counts, so that loops finish and every branch is
# reached: short TX words and, for two programs, short preloaded periods.
SMALL = {2: dict(initial_x=5, initial_osr=5), 5: dict(initial_isr=20, initial_x=5)}


def rp_profile(cfg):
    profile = {k: cfg[k] for k in RP_KEYS if k in cfg}
    profile.setdefault("set_count", 0)
    profile.update(pins=cfg.get("initial_pins", 0), directions=cfg.get("initial_dirs", 0))
    return profile


def preload(rp, cfg):
    for name in ("x", "y", "isr", "osr"):
        if f"initial_{name}" in cfg:
            setattr(rp, name, cfg[f"initial_{name}"])
            if name == "osr":
                rp.shifted_out = 0


def levels(seed):
    rng, out = random.Random(seed), []
    while len(out) < TICKS:
        value = rng.getrandbits(30)
        out.extend([value] * rng.choice((1, 2, 3, 5, 8, 13, 40)))
    return out


def strict(meta, result, cfg, seed, small=False):
    trace = Trace(meta, result, **rp_profile(cfg))
    preload(trace.rp, cfg)
    rng, gpio = random.Random(seed + 1), levels(seed)
    for tick in range(TICKS):
        width = rng.choice((1, 2, 3) if small else (4, 8, 32))
        tx = rng.getrandbits(width) if rng.random() < 0.08 else None
        trace.step(gpio[tick], tx, rng.random() < 0.08)
    return dict(ticks=TICKS, visited=len(trace.visited), words=len(trace.rp.memory),
                edges=trace.edges, pops=trace.pops, pushes=trace.pushes)


def service(meta, result, cfg, seed, mode, small=False):
    profile = rp_profile(cfg)
    rp, engine = pair(meta, result, **profile)
    preload(rp, cfg)
    rng, gpio = random.Random(seed + 1), levels(seed)
    words = [rng.getrandbits(3 if small else 32) for _ in range(TICKS)]
    a = Stream(rp, result.report["pin_map"], mode, seed, words)
    b = Stream(engine, result.report["pin_map"], mode, seed + 1, words)
    assert a.outputs() == b.outputs()
    previous, edges = a.outputs(), 0
    for tick in range(TICKS):
        stimulus = lambda index: (gpio[index], 0, 0)
        left, right = a.advance(stimulus), b.advance(stimulus)
        assert left == right, ("tick mismatch", tick, left, right)
        edges += left.outputs != previous
        previous = left.outputs
    return dict(ticks=TICKS, visited=len(a.visited), words=len(rp.memory), edges=edges,
                pops=len(a.consumed), pushes=len(a.produced))


def main(sources):
    sources = Path(sources)
    manifest = json.loads((HERE / "manifest.json").read_text())
    failures = 0
    rows = []
    for program in manifest["programs"]:
        number, name = program["id"], program["program"]
        path = sources / program["repo"] / program["file"]
        for mode in ("settings", "no_c"):
            result = run.one(path, name, number, mode)
            if result.verdict in run.RUNS:
                break
        else:
            continue
        text = path.read_text(errors="replace")
        if mode == "no_c":
            text = run.strip_c(text)
        meta = next(p for p in converter.parse(text)["programs"] if p["name"] == name)
        conditions = {c["code"] for c in result.report["conditions"]}
        modes = ("fed", "starved") if conditions & {"tx_service", "rx_service"} else ("strict",)
        for check in modes:
            for seed, small in ((1, False), (2, False), (3, False), (4, True), (5, True)):
                row = dict(id=number, program=name, source=mode, check=check, seed=seed, small=small)
                base = CFG[number]
                try:
                    if small and number in SMALL:
                        CFG[number] = (base[0], {**base[1], **SMALL[number]})
                        result = run.one(path, name, number, mode)
                    if check == "strict":
                        row.update(strict(meta, result, CFG[number][1], seed, small), ok=True)
                    else:
                        row.update(service(meta, result, CFG[number][1], seed, check, small), ok=True)
                except Exception as error:
                    failures += 1
                    where = traceback.extract_tb(error.__traceback__)[-1]
                    row.update(ok=False, error=f"{type(error).__name__} {where.name}:{where.lineno} {str(error)[:400]}")
                finally:
                    CFG[number] = base
                rows.append(row)
    (HERE / "model_check.json").write_text(json.dumps(rows, indent=1) + "\n")
    for row in rows:
        if not row["ok"]:
            print(json.dumps(row)[:600])
    for number in sorted({r["id"] for r in rows}):
        mine = [r for r in rows if r["id"] == number and r["ok"]]
        best = max(r["visited"] for r in mine)
        print(number, mine[0]["program"], f"reached {best}/{mine[0]['words']}", "pin changes", max(r["edges"] for r in mine), "pushes", max(r["pushes"] for r in mine))
    print(f"{len(rows)} checks, {failures} failures, {len({r['id'] for r in rows})} programs")


if __name__ == "__main__":
    main(*sys.argv[1:])
