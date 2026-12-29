"""Conservative SDK configuration extraction and Dioscuri pin allocation."""

import math

if __package__:
    from . import pio_convert_reader as reader
    from . import pio_convert_startup as startup
else:
    import pio_convert_reader as reader
    import pio_convert_startup as startup

DEFAULT = dict(
    in_right=True,
    out_right=True,
    autopush=False,
    autopull=False,
    push_threshold=32,
    pull_threshold=32,
    fifo_join="none",
    entry=0,
    initial_pins=0,
    initial_dirs=0,
    initial_isr=0,
    initial_x=0,
    initial_y=0,
    open_drain=0,
    sync_bypass=False,
    output_invert=0,
    clkdiv=1,
    tolerance_ppm=0,
    irq_roles={},
)
RANGES = dict(
    out_base=29,
    set_base=29,
    side_base=29,
    in_base=29,
    jmp_pin=29,
    out_count=32,
    set_count=5,
    sm=3,
    entry=31,
    push_threshold=32,
    pull_threshold=32,
    initial_pins=2**30 - 1,
    initial_dirs=2**30 - 1,
    open_drain=2**30 - 1,
    output_invert=2**30 - 1,
    sync_mask=2**30 - 1,
    initial_osr=2**32 - 1,
    initial_isr=2**32 - 1,
    initial_x=2**32 - 1,
    initial_y=2**32 - 1,
)
RATE = {"sm_hz", "clk_sys_hz", "clkdiv", "tolerance_ppm"}
BOOLEAN = {"in_right", "out_right", "autopush", "autopull", "sync_bypass"}
SETTERS = {
    "out_pins": ("out_base", "out_count"),
    "set_pins": ("set_base", "set_count"),
    "in_pins": ("in_base",),
    "jmp_pin": ("jmp_pin",),
    "sideset_pins": ("side_base",),
    "out_pin_base": ("out_base",),
    "out_pin_count": ("out_count",),
    "set_pin_base": ("set_base",),
    "set_pin_count": ("set_count",),
    "in_pin_base": ("in_base",),
    "sideset_pin_base": ("side_base",),
    "out_shift": ("out_right", "autopull", "pull_threshold"),
    "in_shift": ("in_right", "autopush", "push_threshold"),
    "fifo_join": ("fifo_join",),
    "clkdiv": ("clkdiv",),
}


def configure(p, blocks, overrides, issue, symbols, report, assign):
    c = DEFAULT.copy()
    lines = {}
    meta = p.meta
    if not isinstance(overrides, dict):
        raise ValueError("expected a JSON object of configuration fields")

    def put(k, v, line):
        c[k], lines[k] = v, line

    for group, flag, threshold in (
        ("in", "autopush", "push_threshold"),
        ("out", "autopull", "pull_threshold"),
    ):
        data = meta[group]
        if data:
            line = p.locations["." + group]
            put(group + "_right", data["right"], line)
            put(flag, data[flag], line)
            put(threshold, data["threshold"], line)
            if group == "out":
                put("out_count", data["pinCount"], line)
    if meta["setCount"] is not None:
        put("set_count", meta["setCount"], p.locations[".set"])
    if meta["fifoConfig"]:
        put("fifo_join", meta["fifoConfig"][-2:].lower(), p.locations[".fifo"])
    div = meta["clockDiv"]
    if div:
        put("clkdiv", div["int"] + div["frac"] / 256, p.locations[".clock_div"])
    found, sequence, bypass, unknown = reader.read(
        blocks, p, overrides, symbols, SETTERS, report, issue, assign
    )
    sources = report["field_sources"]
    for key, line in lines.items():
        sources.setdefault(key, dict(file=blocks.source, line=line))
    for key, val in found.items():
        if key != "startup":
            put(key, val, sources[key]["line"])
    for key in (
        "autopull",
        "autopush",
        "in_right",
        "out_right",
        "pull_threshold",
        "push_threshold",
        "fifo_join",
        "clkdiv",
    ):
        if "defaults" in sources:
            sources.setdefault(key, sources["defaults"])
    c["sync_bypass"] = bool(bypass)
    for key, value in overrides.items():
        if key in ("params", "init", "ignore_calls"):
            continue
        if key not in DEFAULT.keys() | RANGES.keys() | RATE:
            raise ValueError(f"unknown configuration field {key}")
        if value is None:
            raise ValueError(f"null override for {key}")
        sources.pop(key, None)
        c[key] = value
        lines[key] = p.line
    for key, v in c.items():
        if v is None:
            continue
        if key in RANGES:
            valid = type(v) is int and int(key.endswith("_threshold")) <= v <= RANGES[key]
        elif key in BOOLEAN:
            valid = type(v) is bool
        elif key in RATE:
            valid = (
                type(v) in (int, float) and math.isfinite(v) and (v >= 0 if key == "tolerance_ppm" else v > 0)
            )
            if key == "clkdiv":
                valid = valid and 1 <= v <= 65536
        elif key == "fifo_join":
            valid = v in ("none", "rx", "tx")
        elif key == "irq_roles":
            valid = isinstance(v, dict) and all(
                str(i) in list("01234567") and r in ("host", "cross_sm") for i, r in v.items()
            )
        if not valid:
            raise ValueError(f"invalid {key}={v!r}")
    if "sync_mask" in overrides:
        c["sync_bypass"] = bool(c["sync_mask"])
    elif "sync_bypass" in overrides:
        c["sync_mask"] = (1 << 30) - 1 if c["sync_bypass"] else 0
    else:
        c["sync_mask"] = bypass & ((1 << 30) - 1)
    windows, deferred, tx = startup.execute(p, sequence, c, overrides, issue, sources, unknown)
    if "clkdiv" in sources and "sm_hz" not in overrides and c.get("clk_sys_hz") and c.get("clkdiv"):
        sources["sm_hz"] = sources["clkdiv"]
    if c.get("initial_osr") is None:
        c.pop("initial_osr", None)
    missing_params = sorted(
        {
            name
            for key, names in unknown.items()
            if key not in overrides
            and not (key == "clkdiv" and "sm_hz" in overrides)
            and not (key == "sync_mask" and "sync_bypass" in overrides)
            and (
                c.get(key) is None
                or key
                in (
                    "sync_mask",
                    "startup",
                    "enable",
                    "guard",
                    "wrap",
                    "wrap_target",
                    "side_opt",
                    "side_size",
                    "side_dirs",
                )
            )
            for name in names
        }
    )
    missing = {k for k, v in c.items() if v is None and k not in RATE}
    for key in sorted(missing):
        issue("missing", lines[key], f"Unresolved configuration field {key}")
    missing.update({"startup", "enable"} & unknown.keys())
    # Keep unknown values visible in the report. Fallbacks only support
    # collecting further diagnostics and never qualify incomplete lowering.
    effective = {k: v if v is not None else DEFAULT.get(k) for k, v in c.items()}
    return c, effective, missing, lines, windows, deferred, tx, missing_params


def clock(c, lines, p, missing, issue):
    hz = c.get("sm_hz")
    if hz is None and c.get("clk_sys_hz") and c.get("clkdiv"):
        hz = c["clk_sys_hz"] / (int(c["clkdiv"] * 256) / 256)
    if hz is None:
        missing.add("sm_hz")
        return None
    ideal = 50_000_000 / hz
    lo = min(65535, max(1, int(ideal)))
    divider = min({lo, min(65535, lo + 1)}, key=lambda d: (abs(50_000_000 / d - hz), d))
    actual = 50_000_000 / divider
    ppm = (actual - hz) / hz * 1e6
    line = lines.get("sm_hz", lines.get("clkdiv", p.line))
    if hz > 50_000_000:
        issue("clock_limit", line, "SM clock exceeds 50 MHz", "cannot_run")
    elif abs(ppm) > c["tolerance_ppm"]:
        issue("rate", line, f"Divider error {ppm:+.3f} ppm exceeds tolerance")
    return dict(requested_hz=hz, divider=divider, actual_hz=actual, error_ppm=ppm)


def _allocate(groups, inputs, pads, levels):
    # A shared numbering makes collisions between pad inputs and outputs
    # impossible. 0..11 are outputs, 12 and 13 denote dedicated inputs.
    def search(i, wiring):
        if i == len(groups):
            return wiring
        output, pins = groups[i]
        slots = list(range(12)) if output else [12, 13, 8, 9, 10, 11]
        starts = range(len(slots) - len(pins) + 1)
        if output:
            # Prefer dedicated outputs already at the requested level on
            # reset. The host must still establish the full latch state.
            def reset_cost(index):
                mismatch = sum(
                    ((levels >> pin) ^ (0xF01 >> (index + bit))) & 1
                    for bit, pin in enumerate(pins)
                    if index + bit < 8
                )
                return mismatch, index

            starts = sorted(starts, key=reset_cost)
        for index in starts:
            add = dict(zip(pins, slots[index:]))
            if any(
                (pin in pads and slot not in range(8, 12)) or (pin in wiring and wiring[pin] != slot)
                for pin, slot in add.items()
            ):
                continue
            combined = wiring | add
            if len(combined) != len(set(combined.values())):
                continue
            result = search(i + 1, combined)
            if result is not None:
                return result
        return None

    groups.sort(key=lambda g: -len(g[1]))
    wiring = search(0, {})
    if wiring is None:
        return None
    return {
        pin: dict(
            input=(slot - 6 if slot < 12 else slot - 12) if pin in inputs else None,
            output=slot if slot < 12 else None,
        )
        for pin, slot in sorted(wiring.items())
    }


def route(p, instructions, c, missing, issue, initial_windows, plan=None):
    ss = p.meta["sideset"]
    outputs, inputs, pads, groups = set(), set(), set(), []
    windows, reads, width = {}, {}, 0
    required = set()
    first = {group: line for group, (line, _) in initial_windows.items()}
    windows.update(dict.fromkeys(first, False))
    for line, i in zip(p.lines, instructions):
        if i.op in (3, 7) and i.sel in (0, 4) or i.op == 5 and i.sel == 0:
            group = "set" if i.op == 7 else "out"
            windows[group] = windows.get(group, False) or i.sel == 4
            first.setdefault(group, line)
        if i.side is not None:
            windows["side"] = ss["pindirs"]
            first.setdefault("side", line)
        if i.op == 2 and i.sel == 0 or i.op == 5 and i.arg & 7 == 0:
            width = max(width, (i.idx or 32) if i.op == 2 else 32)
            first.setdefault("in", line)
        if i.op == 0 and i.sel == 6:
            required.add("jmp_pin")
            first.setdefault("jmp", line)
        if i.op == 1 and i.sel & 3 < 2:
            if i.sel & 1:
                required.add("in_base")
                first.setdefault("in", line)
            reads[line] = i
    if plan:
        windows["side"] = ss["pindirs"]
        first.setdefault("side", p.locations[".side_set"])
    if width:
        required.add("in_base")
    if width > 6:
        issue("input_width", first["in"], f"Reading {width} GPIO bits requires review of bits above six")
    for group in windows:
        required.add(group + "_base")
        if group != "side":
            required.add(group + "_count")
    for key in sorted(required):
        if c.get(key) is None and key not in missing:
            missing.add(key)
            issue("missing", first[key.split("_")[0]], f"Missing {key}")
    for group, direction in windows.items():
        base = c.get(group + "_base")
        count = ss["size"] - ss["optional"] if group == "side" else c.get(group + "_count")
        if count == 0:
            issue("zero_window", first[group], f"Zero-width {group} cannot use ROUTE width zero")
        if count and count > 12:
            issue("output_width", first[group], f"{group} exceeds twelve outputs", "cannot_run")
        if base is None or count is None:
            continue
        pins = range(base, base + count)
        if base + count > 30:
            issue("wrap_gpio", first[group], f"{group} window crosses GPIO 29 or wraps")
        if plan and group == "side":
            groups.append((True, [base + plan.hardware]))
            groups.append((True, [base + bit for bit in plan.order]))
        elif plan and group == "out" and plan.clear:
            groups.append((True, [*pins, *(c["side_base"] + bit for bit in plan.clear)]))
        else:
            groups.append((True, pins))
        outputs.update(pins)
        if direction:
            pads.update(pins)
    if 0 < width <= 6 and c.get("in_base") is not None:
        pins = range(c["in_base"], c["in_base"] + width)
        groups.append((False, pins))
        inputs.update(pins)
    if "jmp_pin" in required and c.get("jmp_pin") is not None:
        inputs.add(c["jmp_pin"])
    waits = {}
    for line, ins in reads.items():
        base = c.get("in_base") if ins.sel & 1 else 0
        if base is not None:
            waits[line] = base + ins.idx
            inputs.add(waits[line])
    if any(pin >= 30 for pin in inputs):
        issue("wrap_gpio", first.get("in", next(iter(reads), p.line)), "Input reaches GPIO 30/31 or wraps")
    grouped = {n for output, group in groups if not output for n in group}
    for pin in sorted(inputs - grouped):
        groups.append((False, [pin]))
    initialized_dirs = set()
    for group, (_, direction) in initial_windows.items():
        base = c.get(group + "_base")
        width_set = ss["size"] - ss["optional"] if group == "side" else c.get("set_count")
        if direction and base is not None and width_set:
            initialized_dirs.update(range(base, base + width_set))
    if "initial_dirs" not in missing:
        for pin in sorted(outputs - pads - initialized_dirs):
            if not c["initial_dirs"] & (1 << pin):
                issue("undriven", p.line, f"GPIO {pin} has no output enable or direction writer")
    output_mask = sum(1 << n for n in outputs)
    if not required & missing and c["initial_dirs"] & ~output_mask:
        issue("extra_drive", p.line, "Initial directions drive a GPIO outside output windows")
    pads |= outputs & inputs
    for pin in outputs:
        if (c["open_drain"] >> pin) & 1 or (
            "initial_dirs" not in missing and not (c["initial_dirs"] >> pin) & 1
        ):
            pads.add(pin)
    if not required & missing and c["open_drain"] & ~output_mask:
        issue("od", p.line, "Open-drain declaration outside programmed outputs")
    if len(inputs) > 6 or len(outputs) > 12 or len(pads) > 4:
        issue("capacity", p.line, "Insufficient input, output or bidirectional pads", "cannot_run")
    if required & missing or any(k in missing for k in ("initial_dirs", "initial_pins", "open_drain")):
        return {}, {}, {}
    if (
        any(pin >= 30 for pin in outputs | inputs)
        or width > 6
        or len(pads) > 4
        or len(inputs) > 6
        or len(outputs) > 12
    ):
        return {}, {}, {}
    mapping = _allocate(groups, inputs, pads, c["initial_pins"])
    if mapping is None:
        issue("routing", p.line, "Contiguous pin windows cannot share the available pads", "cannot_run")
        return {}, {}, {}
    # Pure inputs on pads are left released.
    for pin in inputs - outputs:
        mapping[pin]["output"] = None
    route = 1
    for group, shift, count_shift in (("out", 1, 5), ("set", 9, 13), ("side", 20, None)):
        if group in windows and (group == "side" or c[group + "_count"]):
            base = c[group + "_base"]
            if plan and group == "side":
                base += plan.hardware
            route |= mapping[base]["output"] << shift
            if count_shift:
                count = c[group + "_count"]
                if plan and group == "out":
                    count += len(plan.clear)
                route |= count << count_shift
    if plan:
        route |= mapping[c["side_base"] + plan.order[0]]["output"] << 9
        route |= len(plan.order) << 13
    if width:
        route |= mapping[c["in_base"]]["input"] << 17
    if "jmp_pin" in required:
        route |= mapping[c["jmp_pin"]]["input"] << 24
    if ss and ss["pindirs"]:
        route |= 1 << 27
    pins, dirs, od = 0xF01, 0xFF, 0
    for pin in outputs:
        bit = 1 << mapping[pin]["output"]
        if c["initial_dirs"] & (1 << pin):
            dirs |= bit
        if c["open_drain"] & (1 << pin):
            od |= bit
        pins = pins | bit if c["initial_pins"] & (1 << pin) else pins & ~bit
    return (
        mapping,
        {line: mapping[pin]["input"] for line, pin in waits.items()},
        dict(ROUTE=route, DIRS=dirs, OD=od, PINS=pins, PINCTRL=0, FILTER=0),
    )
