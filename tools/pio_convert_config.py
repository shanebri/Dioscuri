"""Conservative SDK configuration extraction and Dioscuri pin allocation."""

import math
import re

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


def literal(token):
    if token in ("true", "false"):
        return token == "true"
    if token in ("PIO_FIFO_JOIN_NONE", "PIO_FIFO_JOIN_TX", "PIO_FIFO_JOIN_RX"):
        return token.split("_")[-1].lower()
    if re.fullmatch(r"(?:0[xX][a-fA-F0-9]+|0[bB][01]+|0|[1-9]\d*)[uUlL]*", token):
        return int(token.rstrip("uUlL"), 0)
    if re.fullmatch(r"\d+\.\d*[fF]?", token):
        return float(token.rstrip("fF"))
    return None


def sdk_blocks(program, blocks):
    """A shared initializer may live under a different .program (e.g. SPI)."""
    for owner, line, block in blocks:
        if block["lang"] != "c-sdk":
            continue
        code = re.sub(
            r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"',
            lambda m: "\n" * m[0].count("\n") + " ",
            block["contents"],
            flags=re.S,
        )
        names = re.findall(r"\b(\w+)_program_get_default_config\s*\(", code)
        if program.name in names or owner in ("", program.name):
            yield line + 1, code


def _conditional_ranges(code):
    """Find simple C control bodies without interpreting their predicates."""

    def closing(start, left, right):
        depth = 0
        for index in range(start, len(code)):
            depth += (code[index] == left) - (code[index] == right)
            if not depth:
                return index + 1
        return len(code)

    for match in re.finditer(r"\b(?:if|switch|for|while)\s*\(|\belse\b|#\s*if", code):
        if match[0].startswith("#"):
            yield match.start(), len(code)
            return
        at = closing(match.end() - 1, "(", ")") if match[0].endswith("(") else match.end()
        while at < len(code) and code[at].isspace():
            at += 1
        if code[at : at + 1] == "{":
            end = closing(at, "{", "}")
        else:
            end = code.find(";", at)
            if end < 0:
                end = len(code)
        yield at, end


def _initial_set(code, at, conditional):
    """Recognize a literal SET in straight-line setup for this PIO and SM."""
    if any(lo <= at < hi for lo, hi in conditional):
        return None
    call = re.match(
        r"pio_sm_exec(?:_wait_blocking)?\s*\(\s*(\w+)\s*,\s*(\w+)\s*,\s*([^;]+?)\s*\)\s*;", code[at:]
    )
    if not call:
        return None
    pio, sm, instruction = call.groups()
    pair = rf"\s*{pio}\s*,\s*{sm}\s*,"
    prefix = code[:at]
    start = max(prefix.rfind("{"), prefix.rfind("}")) + 1
    init = re.search(rf"\bpio_sm_init\s*\({pair}[^;]+\)\s*;", prefix[start:])
    tail = re.split(r"[{}]", code[at:], maxsplit=1)[0]
    if init:
        start += init.end()
    elif not re.search(rf"\bpio_sm_set_enabled\s*\({pair}\s*(?:true|1)\s*\)", tail):
        return None
    if re.search(r"\bpio_(?:sm_set_enabled|set_sm_mask_enabled|enable_sm_mask_in_sync)\b", prefix[start:]):
        return None
    if re.search(
        r"\bpio_sm_(?:init|set_(?:consecutive_pindirs|pins_with_mask\w*|pindirs_with_mask\w*))\s*\(", tail
    ):
        return None
    encoded = re.fullmatch(r"pio_encode_set\s*\(\s*pio_(x|y|pins|pindirs)\s*,\s*(\w+)\s*\)", instruction)
    if encoded:
        value = literal(encoded[2])
        if type(value) is int and value < 32:
            return encoded[1], value
    raw = literal(instruction)
    if type(raw) is int and raw >> 8 == 0xE0:
        dest = {0: "pins", 1: "x", 2: "y", 4: "pindirs"}.get(raw >> 5 & 7)
        if dest:
            return dest, raw & 31
    return None


def sdk_values(p, blocks, put, issue):
    sets = []
    for start, code in sdk_blocks(p, blocks):
        conditional = list(_conditional_ranges(code))
        for m in re.finditer(
            r"\b(sm_config_set_\w+|pio_sm_init|pio_sm_set_consecutive_pindirs|"
            r"pio_sm_set_(?:pins|pindirs)_with_mask(?:64)?)\s*\(([^;]*)\)\s*;",
            code,
        ):
            line = start + code.count("\n", 0, m.start())
            name = m[1].removeprefix("sm_config_set_")
            args = [a.strip() for a in m[2].split(",")]
            vals = [literal(a) for a in args]
            if any(lo <= m.start() < hi for lo, hi in conditional):
                if name == "pio_sm_init":
                    put("entry", None, line)
                    continue
                vals = [None] * len(vals)
            if name in SETTERS:
                keys = SETTERS[name]
                if len(args) != len(keys) + 1:
                    issue("sdk", line, f"Cannot interpret {name} arguments")
                    continue
                for key, value in zip(keys, vals[1:]):
                    if key in BOOLEAN and value in (0, 1):
                        value = bool(value)
                    put(key, value, line)
            elif name in ("clkdiv_int_frac", "clkdiv_int_frac8") and len(vals) == 3:
                i, f = vals[1:]
                put("clkdiv", None if None in (i, f) else (i or 65536) + f / 256, line)
            elif name == "pio_sm_init" and len(args) == 4:
                arg = re.sub(r"\s+", "", args[2])
                base = re.search(rf"\b{p.name}_program_get_default_config\s*\(\s*(\w+)\s*\)", code)
                entry = None
                if base:
                    offset = base[1]
                    if arg == offset:
                        entry = 0
                    elif arg.startswith(offset + "+"):
                        tail = arg[len(offset) + 1 :]
                        entry = p.labels.get(tail.removeprefix(p.name + "_offset_"), literal(tail))
                    elif offset.isdigit() and arg.isdigit():
                        entry = int(arg) - int(offset)
                elif arg == "0":
                    entry = 0
                put("entry", entry, line)
            elif name == "pio_sm_set_consecutive_pindirs" and len(vals) == 5:
                pin, count, high = vals[2:]
                if type(pin) is int and type(count) is int and high in (0, 1) and pin + count <= 30:
                    mask = ((1 << count) - 1) << pin
                    put("initial_dirs", (mask, mask if high else 0), line)
                elif high is not False:
                    put("initial_dirs", None, line)
            elif "_with_mask" in name and len(vals) == 4:
                key = "initial_dirs" if "pindirs" in name else "initial_pins"
                data, mask = vals[2:]
                put(key, (mask, mask & data) if type(mask) is int and type(data) is int else None, line)
            else:
                issue("sdk", line, f"Review unhandled SDK setting {name}")
        for m in re.finditer(
            r"\b(?:pio_sm_exec\w*|gpio_set_(?:oe|out|in)over|pio_set_input_sync_bypass\w*|"
            r"pio_sm_set_(?!enabled\b|consecutive_pindirs\b|(?:pins|pindirs)_with_mask(?:64)?\b)\w+|"
            r"input_sync_bypass|instr_mem|execctrl|shiftctrl|pinctrl|pio_encode_jmp)\b",
            code,
        ):
            line = start + code.count("\n", 0, m.start())
            action = _initial_set(code, m.start(), conditional) if m[0].startswith("pio_sm_exec") else None
            if action:
                sets.append((line, *action))
            elif "sync_bypass" in m[0]:
                put("sync_bypass", True, line)
            else:
                issue("sdk", line, f"Review host operation {m[0]} before porting")

    return sets


def _apply_sets(p, sets, c, overrides):
    windows = {}
    ss = p.meta["sideset"]

    def window(group, line, direction):
        first, earlier = windows.get(group, (line, False))
        windows[group] = first, earlier or direction

    for line, dest, value in sets:
        if dest in ("x", "y"):
            key = "initial_" + dest
            if key not in overrides:
                c[key] = value
        else:
            key = "initial_dirs" if dest == "pindirs" else "initial_pins"
            window("set", line, dest == "pindirs")
            base, count = c.get("set_base"), c.get("set_count")
            if key not in overrides and base is not None and count and c[key] is not None:
                mask = ((1 << count) - 1) << base
                c[key] = (c[key] & ~mask) | ((value << base) & mask)
        # A SET with no timing bits also drives mandatory side-set low.
        if ss and not ss["optional"]:
            window("side", line, ss["pindirs"])
            key = "initial_dirs" if ss["pindirs"] else "initial_pins"
            if key not in overrides and c.get("side_base") is not None and c[key] is not None:
                c[key] &= ~(1 << c["side_base"])
    return windows


def configure(p, blocks, overrides, issue):
    c = DEFAULT.copy()
    lines = {}
    meta = p.meta
    if not isinstance(overrides, dict):
        raise ValueError("expected a JSON object of configuration fields")

    def put(k, v, line):
        if isinstance(v, tuple):
            mask, data = v
            v = None if c.get(k) is None else (c[k] & ~mask) | data
        # Conflicting SDK branches are runtime-dependent.
        elif k in seen and v != c.get(k):
            v = None
        c[k], lines[k] = v, line
        seen.add(k)

    seen = set()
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
    seen.clear()
    sets = sdk_values(p, blocks, put, issue)
    for key, value in overrides.items():
        if key not in DEFAULT.keys() | RANGES.keys() | RATE:
            raise ValueError(f"unknown configuration field {key}")
        if value is None:
            raise ValueError(f"null override for {key}")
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
    if c["sync_bypass"]:
        issue("sync", lines["sync_bypass"], "Input synchronizer bypass is unavailable")
    windows = _apply_sets(p, sets, c, overrides)
    if any(c[key] for key in ("initial_isr", "initial_x", "initial_y")) and (
        meta["origin"] > 0
        or c["entry"]
        and not (meta["sideset"] and meta["sideset"]["size"] - meta["sideset"]["optional"] > 1)
    ):
        issue("preload", p.line, "Register preload requires reset PC 0 for RESUME")
    missing = {k for k, v in c.items() if v is None and k not in RATE}
    for key in sorted(missing):
        issue("missing", lines[key], f"Unresolved configuration field {key}")
    # Keep unknown values visible in the report. Fallbacks only support
    # collecting further diagnostics and never qualify incomplete lowering.
    effective = {k: v if v is not None else DEFAULT.get(k) for k, v in c.items()}
    return c, effective, missing, lines, windows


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
        width_set = 1 if group == "side" else c.get("set_count")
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
