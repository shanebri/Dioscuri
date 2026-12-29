"""Compare three source-only passes with the frozen hand transcription.

Run python3 test/pio_batch/extract.py SOURCES. SOURCES contains the repository
directories at the revisions in manifest.json. Read upstream files as text only.
"""

import argparse
import collections
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE)]
from config import CFG  # noqa: E402
from tools.pio_convert import convert  # noqa: E402

RUNS = ("unchanged", "converted")
MODES = ("host", "assign_pins", "params")
# These observations explain the comparison. They never enter the converter.
# Keying differences by both observed values makes changed evidence fail closed.
DIFFERENCES = {}


def differences(ids, reason, **fields):
    for n in ids:
        for key, (old, new) in fields.items():
            DIFFERENCES[n, key, old, new] = reason


differences(
    [16],
    "rp2040_sdio.c:825 bypasses CMD, CLK and all four data pins on the same PIO. The hand mask covers only CMD and CLK.",
    sync_mask=(12, 252),
)
differences(
    [27],
    "usb_rx.pio:201,210-213 selects the edge detector in the EOP helper, uses DM for JMP, leaves FIFOs separate and disables autopush. The hand entries for 27 and 28 are transposed.",
    jmp_pin=(2, 3),
    fifo_join=("rx", "none"),
    in_right=(True, False),
    autopush=(True, False),
)
differences(
    [28],
    "usb_rx.pio:174,184-189 selects the NRZI decoder in the RX helper, uses DP for JMP and enables right shifts and autopush. The hand entries for 27 and 28 are transposed.",
    jmp_pin=(3, 2),
    in_right=(False, True),
    autopush=(False, True),
)
differences(
    [32],
    "dvi_serialiser.pio:2,33,45,50 has mandatory two-bit side-set. SDK pio.c:423 injects a JMP with side zero during init, clearing the earlier high bit.",
    initial_pins=(8, 0),
)
differences(
    [44],
    "cosmic_unicorn.hpp:16-24 and cosmic_unicorn.cpp:249-261 use GPIO 13 for clock, 14-16 for SET and 17-20 for rows. The hand profile remaps the bus and omits the initial highs on 16-20.",
    out_base=(2, 17),
    set_base=(6, 14),
    side_base=(9, 13),
    initial_dirs=(1020, 2088960),
)
differences(
    [46],
    "ledpanel.h:72-85 and ledpanel_worker.c:185-189 use GPIO 2-15 with latch at 13. The hand profile shifts the whole bus down by two.",
    out_base=(0, 2),
    side_base=(11, 13),
    initial_dirs=(16383, 65532),
)
differences(
    [47, 48],
    "onewire.cpp:18,45-62 binds every window to the constant GPIO 15, ignoring the constructor argument. The hand profile remaps it to 2.",
    out_base=(2, 15),
    set_base=(2, 15),
    side_base=(2, 15),
    in_base=(2, 15),
)
differences(
    [50],
    "Z80.pio:8-18 and Z80.c:41-62 put DIR and OE at GPIO 20-21 beyond the address and strobe pins. The hand profile packs them at 10-11.",
    set_base=(10, 20),
    initial_dirs=(4092, 3146748),
)

GAPS = {
    5: "Servo.cpp:95-100 loads the example period into ISR and calls write(value) to supply the pulse before MOV X. Lines 123-139 clamp it, so zero is not a demonstrated preload.",
    6: "can2040.c:150-207 configures several SMs through registers. Lines 233 and 242 also patch instructions directly.",
    8: "probe.c:158 and probe.pio:102-118 depend on board-specific SWD and clock pin macros absent from these inputs.",
    9: "joybus.pio:74,85 have different entry points (send 5 and receive 0). No init selector is supplied.",
    12: "LogicAnalyzer.pio:297-305,1125,1178,1187 needs the build's input base and board-specific pin map.",
    14: "LogicAnalyzer_Capture.c:995-1001 uses a build-specific input base and mapped trigger pin.",
    17: "rp2040_sdio.c:399-404 injects OUT with autopull and writes SHIFTCTRL directly. The reader cannot prove the startup transfer.",
    18: "rp2040_sdio.c:499,539-546,582 has different caller paths, including an IRQ path. They do not prove a common stopped-SM state.",
    24: "audio_pwm.c:47-51,177-241 constructs SDK names by token pasting under an unresolved SDK guard. No unconditional initializer was established.",
    25: "scanvideo.c:1029-1059 uses the separate video_htiming configuration and build-dependent sideset, without a proven initializer for this program.",
    26: "sd_card.c:568-582 uses a board macro for the command pin and configures another SM with the same program.",
    29: "usb_tx.pio:110-131 sets the latch and pin windows. It does not establish the hand profile's output direction mask.",
    32: "dvi_serialiser.c:24-41 and dvi_serialiser.pio:39-49 depend on build-time debug and packing settings and per-lane overrides.",
    41: "hub75.pio:69-72 injects OUT Y before putting the latch count, with autopull on. The preload may stall.",
    42: "pwm_cluster.cpp:274-291,366 derives the output span from a constructor-built channel map. The direction mask alone does not establish those values.",
}
GAPS[13] = GAPS[12]
GAPS[10] = GAPS[11] = (
    "LogicAnalyzer.pio:297-317,483-575 requires an unspecified board build and complex-trigger support."
)
GAPS[22] = GAPS[23] = (
    "scanvideo.c:1429-1461,1722-1734 loads a modified image and selects setup indirectly. The common helper alone does not identify the SM."
)
for n in range(34, 40):
    GAPS[n] = (
        "vga.cpp:609-662 selects dynamic layers, SMs and wrap addresses at runtime using generic SDK configurations."
    )


def explain(number, key, value):
    if value is not None:
        return DIFFERENCES.get((number, key, CFG[number][1][key], value))
    if key == "sm_hz" and number == 9:
        return "joybus.pio:59-62 divides integers before conversion to float. The hand rate assumes exact division. No system clock supplied."
    if key == "sm_hz":
        return "No source clock supplied. A divider or a protocol target alone does not establish the actual rate."
    if key == "irq_roles":
        return "The reader does not infer host or peer IRQ ownership from interrupt handlers."
    return GAPS.get(number)


def compare(number, r):
    fields = {}
    for key, hand in CFG[number][1].items():
        if key == "params":
            continue
        loc = r.get("field_sources", {}).get(key)
        value = r.get("config", {}).get(key) if loc else None
        if key == "sm_hz":
            value = (r.get("rate") or {}).get("requested_hz")
        status = "missing" if value is None else "match" if hand == value else "different"
        data = dict(status=status, hand=hand, extracted=value)
        if loc:
            data.update(loc)
        if status != "match":
            data["reason"] = explain(number, key, value)
        fields[key] = data
    return fields


def additional(number, r):
    """Record explicit settings outside the hand table separately from its denominator."""
    locations = r.get("field_sources", {})
    result = {}
    for key, value in r.get("config", {}).items():
        source = locations.get(key)
        if key in CFG[number][1] or value is None or not source or source == locations.get("defaults"):
            continue
        if key == "sm":
            reason = "The hand profile did not specify a state machine number."
        elif key == "clkdiv":
            reason = "The driver sets the divider. The hand table does not compare dividers directly."
        elif number == 28 and key in ("fifo_join", "initial_osr"):
            reason = "The RX helper joins the receive queue and injects MOV NOT into OSR. The hand profile used the edge detector's setup."
        elif number == 42 and key == "fifo_join":
            reason = "pwm_cluster.cpp:368 explicitly selects separate queues, the implicit hand default."
        elif number == 44 and key == "initial_pins":
            reason = "The driver sets GPIO 16-20 high before init. The hand profile did not include the pin levels."
        elif (
            key in ("entry", "initial_dirs", "initial_pins", "initial_x")
            and value == 0
            or key.endswith("_threshold")
            and value == 32
        ):
            reason = "Explicit in the source and equal to the implicit converter default."
        else:
            reason = None
        result[key] = dict(status="missing", hand=None, extracted=value, reason=reason, **source)
    return result


def run(root, case, spec):
    number, name = case["id"], case["program"]
    repo = root / case["repo"]
    text = (repo / case["file"]).read_text(errors="replace")
    files = {f: (repo / f).read_text(errors="replace") for f in spec["host"]}
    row = dict(id=number, program=name)
    assumptions = {}
    for mode in MODES:
        config = {name: {"params": spec["params"]}} if mode == "params" else {}
        results = convert(text, config, host=files, assign_pins=mode == "assign_pins", source=case["file"])
        r = next(x.report for x in results if x.name == name)
        row[mode] = r["verdict"]
        if row[mode] in RUNS:
            assumptions[mode] = r.get("assumptions", [])
    row.update(
        assumptions=assumptions,
        missing_params=r.get("missing_params", []),
        conditions=sorted({a["code"] for a in r["conditions"]}),
        fields=compare(number, r),
        source_only=additional(number, r),
        candidate_inits=r.get("candidate_inits", []),
        host_exec=[{k: v for k, v in e.items() if k != "instruction"} for e in r.get("host_exec", [])],
    )
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--output", type=Path, default=HERE / "extracted.json")
    args = parser.parse_args()
    specs = json.loads((HERE / "host.json").read_text())
    baseline = json.loads((HERE / "results.json").read_text())
    manifest = json.loads((HERE / "manifest.json").read_text())
    rows = []
    errors = []
    for case, old in zip(manifest["programs"], baseline, strict=True):
        n = case["id"]
        if n != old["id"] or old["program"] != case["program"]:
            raise ValueError("Manifest and baseline disagree")
        row = run(args.sources, case, specs[str(n)])
        row["hand_verdict"] = old["settings"]["verdict"]
        rows.append(row)
        if all(old[k]["verdict"] not in RUNS for k in ("settings", "no_c")):
            for mode in MODES:
                if row[mode] in RUNS:
                    errors.append(f"{n} unexpected runs verdict in {mode}")
        for k, d in (row["fields"] | row["source_only"]).items():
            if d["status"] != "match" and not d["reason"]:
                errors.append(f"{n} unexplained {k}")
    counts = {mode: collections.Counter(r[mode] for r in rows) for mode in MODES}
    field_counts = collections.Counter(f["status"] for r in rows for f in r["fields"].values())
    result = dict(
        counts=counts,
        fields=field_counts,
        source_only=sum(len(r["source_only"]) for r in rows),
        programs=rows,
    )
    args.output.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(dict(counts=counts, fields=field_counts)))
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
