"""Conservative SDK configuration extraction and Dioscuri pin allocation."""

import math
import re

if __package__:
    from . import pio_convert_c as cexpr
    from . import pio_convert_startup as startup
else:
    import pio_convert_c as cexpr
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


def _body_end(code, start):
    depth = 1
    for n in range(start, len(code)):
        depth += (code[n] == "{") - (code[n] == "}")
        if not depth:
            return n
    return len(code)


def sdk_values(p, blocks, put, issue, overrides, symbols):
    """Read ordered calls in an initializer. Never cross function boundaries."""
    sequence = []
    params = overrides.get("params", {})
    if not isinstance(params, dict) or any(
        not re.fullmatch(r"[a-zA-Z_]\w*", k) or type(v) not in (int, bool) or not -(1 << 63) <= v < 1 << 64
        for k, v in params.items()
    ):
        raise ValueError("params must map identifiers to integers or booleans")
    unknown = {}
    initialized = False
    bypass = 0
    for start, code in sdk_blocks(p, blocks):
        conditional = list(_conditional_ranges(code))
        names = {**symbols, **p.meta["publicSymbols"]}
        env = {
            **names,
            **{p.name + "_" + k: v for k, v in names.items()},
            **{p.name + "_offset_" + k: v for k, v in p.meta["publicLabels"].items()},
        }
        origin = max(p.meta["origin"], 0)
        base = re.search(rf"\b{p.name}_program_get_default_config\s*\(\s*(\w+)\s*\)", code)
        offset = base[1] if base else None
        functions = []
        for m in re.finditer(r"\b(?!(?:if|for|switch|while)\b)\w+\s*\(([^;{}()]*)\)\s*\{", code):
            functions.append((m.end(), _body_end(code, m.end()), m[1]))
        owners = [
            (lo, hi, args) for lo, hi, args in functions if re.search(r"\bpio_sm_init\s*\(", code[lo:hi])
        ]
        if len(owners) > 1:
            issue("sdk", start, "Multiple SDK initializers require review")
            continue
        lo, hi, signature = owners[0] if owners else (0, len(code), "")
        formals = {arg.split()[-1].lstrip("*"): arg.split()[0] for arg in signature.split(",") if arg.strip()}
        aliases = {}
        # Declarations that depend on the loader's offset can also be
        # evaluated in the relocated address space, only for entry and JMP.
        relocated = {offset: origin} if offset and offset.isidentifier() else {}
        active = enabled = stopped = False
        target = None
        last = None
        bindings = set()
        prior_targets, config_objects = set(), set()

        def identity(arg):
            return aliases.get(arg, arg)

        def stop(message):
            nonlocal stopped
            issue("sdk", line, message)
            stopped = True

        def dependencies(expr):
            # Unmodeled local arithmetic (often a floating divider) can
            # hide formal arguments. Report their names without folding it.
            names = set()
            for token in cexpr.TOKEN.findall(expr):
                item = env.get(token)
                if isinstance(item, cexpr.Unknown):
                    names.update(item.names)
            return names

        def value(arg, key, *, address=False):
            if cond:
                return None
            if arg in ("PIO_FIFO_JOIN_NONE", "PIO_FIFO_JOIN_RX", "PIO_FIFO_JOIN_TX") or re.fullmatch(
                r"\d+\.\d*[fF]?", arg
            ):
                return literal(arg)
            local = env.copy()
            if address:
                local.update(relocated)
            try:
                return int(cexpr.integer(arg, local))
            except cexpr.Unknown as e:
                names = e.names | dependencies(arg)
                unknown.setdefault(key, set()).update(names & formals.keys() if signature else names)
            except (ValueError, ArithmeticError, RecursionError, IndexError):
                pass
            return None

        # Keep direct hardware accesses and host helpers visible even outside init.
        for m in re.finditer(
            r"\b(input_sync_bypass|instr_mem|execctrl|shiftctrl|pinctrl|gpio_set_(?:oe|in)over|pio_encode_jmp)\b",
            code,
        ):
            line = start + code.count("\n", 0, m.start())
            if m[0] == "input_sync_bypass":
                if not (lo <= m.start() < hi and re.match(r"\s*\|?=(?!=)", code[m.end() :])):
                    bypass = (1 << 30) - 1
            elif m[0] != "pio_encode_jmp" or not lo <= m.start() < hi:
                issue("sdk", line, f"Review host operation {m[0]} before porting")

        events = re.compile(
            r"#[ \t]*define[ \t]+(?P<macro>\w+)[ \t]+(?P<definition>[^\n]+)"
            r"|\b(?P<raw>input_sync_bypass)\s*(?P<op>\|?=)(?![=])\s*(?P<bits>[^;{}]+);"
            r"|\b(?P<const>const\s+)?(?P<type>uint(?:8_t|16_t|32_t|64_t)?|int(?:8_t|16_t|32_t|64_t)?|bool|PIO|unsigned(?:\s+int)?)\s+(?P<var>\w+)\s*=\s*(?P<expr>[^;{}]+);"
            r"|(?:(?:\+\+|--)\s*(?P<pre>\w+)|\b(?P<post>\w+)\s*(?:\+\+|--|(?:<<|>>|[-+*/|&^%])=))"
            r"|\b(?P<assign>\w+)\s*=(?!=)\s*(?P<rhs>[^;{}]+);"
            r"|\b(?P<call>(?!(?:if|switch|while|for)\b)\w+)\s*\((?P<args>[^;{}]*)\)\s*;"
        )
        # If a setup operation is hidden inside a larger expression or
        # outside the selected initializer, do not silently skip its effects.
        calls = {
            m.start()
            for m in re.finditer(
                r"\b(?:pio_sm_init|pio_sm_exec\w*|sm_config_set_\w+|gpio_set_outover|pio_set_input_sync_bypass\w*)\s*\(",
                code,
            )
        }
        bound = False
        for m in events.finditer(code):
            if m.start() >= hi:
                break
            if m.start() < lo and (
                not (m["macro"] or m["const"]) or any(a <= m.start() < b for a, b, _ in functions)
            ):
                continue
            if m.start() >= lo and not bound:
                for name, typ in formals.items():
                    v = params.get(name, cexpr.Unknown(name))
                    if name in params and typ in cexpr.TYPES:
                        v = cexpr.Number(int(bool(v)) if typ == "bool" else v, *cexpr.TYPES[typ])
                    env[name] = v
                if not signature:
                    env.update(params)
                bound = True
            line = start + code.count("\n", 0, m.start())
            cond = any(a <= m.start() < b for a, b in conditional)
            if active and not enabled and not stopped and last is not None and code[last : m.start()].strip():
                stop("Unmodeled statement interrupts startup")
            last = m.end()
            if changed := m["pre"] or m["post"]:
                env[changed] = cexpr.Unknown(changed)
                relocated.pop(changed, None)
                # Invalidate the modified binding. A loop counter initialized
                # from a pin number need not be a PIO or SM identifier.
                aliases[changed] = f"modified({changed})"
                if active:
                    stop("Mutation of a startup value or alias")
                continue
            if m["raw"]:
                data = value(m["bits"], "sync_mask")
                if data is None:
                    bypass = (1 << 30) - 1
                else:
                    bypass = data | (bypass if m["op"] == "|=" else 0)
                if active:
                    stop("Direct synchronizer access after initialization")
                continue
            var = m["macro"] or m["var"] or m["assign"]
            if var:
                expr = (m["definition"] or m["expr"] or m["rhs"] or "").strip()
                if active and not enabled and ("(" in expr and re.search(r"\b\w+\s*\(", expr) or m["assign"]):
                    stop("Unmodeled assignment interrupts startup")
                if m["assign"]:
                    selected = re.fullmatch(
                        r"(\w+)\s*\?\s*(\w+)_program_get_default_config\([^()]*\)\s*:\s*(\w+)_program_get_default_config\([^()]*\)",
                        expr,
                    )
                    if selected and selected[1] in params and p.name in selected.groups()[1:]:
                        if selected[2 if params[selected[1]] else 3] != p.name:
                            stop("Parameter selects a different PIO program")
                if m["assign"] or var in bindings or cond:
                    env[var] = cexpr.Unknown(*(dependencies(expr) or {var}))
                    relocated.pop(var, None)
                    if var in aliases or var in aliases.values():
                        stop("Reassigned PIO or SM alias")
                    aliases.pop(var, None)
                    if target and var in target:
                        stop("PIO or SM binding changed")
                    continue
                bindings.add(var)
                if expr.isidentifier():
                    aliases[var] = identity(expr)
                if m["macro"]:
                    env[var] = cexpr.Macro(expr)
                elif m["const"]:
                    for dest, scope in ((env, env), (relocated, env | relocated)):
                        try:
                            val = cexpr.integer(expr, scope)
                            cast = m["type"].replace("unsigned int", "unsigned")
                            if cast in cexpr.TYPES:
                                val = cexpr.Number(
                                    int(bool(val)) if cast == "bool" else val, *cexpr.TYPES[cast]
                                )
                            dest[var] = val
                        except cexpr.Unknown as e:
                            dest[var] = e
                        except (ValueError, ArithmeticError, RecursionError, IndexError):
                            dest[var] = cexpr.Unknown(var)
                else:
                    env[var] = cexpr.Unknown(*(dependencies(expr) or {var}))
                continue
            call = m["call"]
            calls.discard(m.start())
            if call == "pio_sm_set_enabled" and not active:
                stop("Enable before initializer")
                continue
            args = cexpr.arguments(m["args"])
            name = call.removeprefix("sm_config_set_")
            if call == "pio_sm_init":
                if initialized or len(args) != 4:
                    stop("Second or malformed initializer")
                    continue
                initialized = active = True
                target = tuple(map(identity, args[:2]))
                if (
                    cond
                    or any(not re.fullmatch(r"\w+", x) for x in target)
                    or any(pair != target for pair in prior_targets)
                ):
                    stop("Conditional or inconsistent PIO/SM initializer")
                if config_objects and config_objects != {identity(args[3])}:
                    stop("SM configuration object differs from initializer")
                entry = value(args[2], "entry", address=True)
                put("entry", None if entry is None else entry - origin, line)
                continue
            if active and not enabled and call == "pio_sm_set_enabled":
                if (
                    len(args) != 3
                    or tuple(map(identity, args[:2])) != target
                    or value(args[2], "enable") != 1
                ):
                    stop("Unresolved enable target or state")
                enabled = True
                continue
            if call in ("pio_sm_exec", "pio_sm_put", "pio_sm_put_blocking"):
                if (
                    not active
                    or enabled
                    or stopped
                    or cond
                    or len(args) != 3
                    or tuple(map(identity, args[:2])) != target
                ):
                    stop("Unsafe or mismatched startup call " + call)
                    continue
                is_put = call.startswith("pio_sm_put")
                val = value(
                    args[2],
                    "startup",
                    address=not is_put and ("pio_encode_jmp" in args[2] or "pio_encode_" not in args[2]),
                )
                if val is not None and not is_put and val >= 0x2000 and "pio_encode_" not in args[2]:
                    # Raw non-branch words must be known independent of placement.
                    val = value(args[2], "startup")
                if val is None or not is_put and val not in range(65536):
                    stop("Unknown or invalid startup operand in " + call)
                    continue
                sequence.append((line, "put" if is_put else "exec", val & 0xFFFFFFFF))
                continue
            if (
                active
                and not enabled
                and call != "gpio_set_outover"
                and not call.startswith("pio_set_input_sync_bypass")
            ):
                stop("Unmodeled startup call " + call)
                continue
            if enabled and call.startswith(
                ("pio_sm_", "sm_config_set_", "gpio_set_outover", "pio_set_input_sync")
            ):
                stop("Configuration after enable requires review")
                continue
            if call.startswith("sm_config_set_"):
                config_objects.add(identity(args[0]))
                if name in SETTERS and len(args) == len(SETTERS[name]) + 1:
                    for key, arg in zip(SETTERS[name], args[1:]):
                        val = value(arg, key)
                        if key in BOOLEAN and val in (0, 1):
                            val = bool(val)
                        put(key, val, line)
                elif name in ("clkdiv_int_frac", "clkdiv_int_frac8") and len(args) == 3:
                    i, f = (value(a, "clkdiv") for a in args[1:])
                    put("clkdiv", None if None in (i, f) else (i or 65536) + f / 256, line)
                else:
                    issue("sdk", line, f"Review unhandled SDK setting {name}")
            elif call == "pio_sm_set_consecutive_pindirs" and len(args) == 5:
                prior_targets.add(tuple(map(identity, args[:2])))
                pin, count, high = (value(a, "initial_dirs") for a in args[2:])
                if (
                    type(pin) is int
                    and type(count) is int
                    and high in (0, 1)
                    and 0 <= pin <= 30
                    and 0 <= count <= 30 - pin
                ):
                    mask = ((1 << count) - 1) << pin
                    put("initial_dirs", (mask, mask if high else 0), line)
                elif high != 0:
                    put("initial_dirs", None, line)
            elif re.fullmatch(r"pio_sm_set_(?:pins|pindirs)_with_mask(?:64)?", call) and len(args) == 4:
                prior_targets.add(tuple(map(identity, args[:2])))
                key = "initial_dirs" if "pindirs" in call else "initial_pins"
                data, mask = (value(a, key) for a in args[2:])
                put(key, (mask, mask & data) if type(data) is int and type(mask) is int else None, line)
            elif call == "gpio_set_outover" and len(args) == 2:
                pin, mode = (value(a, "output_invert") for a in args)
                if pin not in range(30) or mode not in (0, 1):
                    put("output_invert", None, line)
                else:
                    put("output_invert", (1 << pin, mode << pin), line)
            elif call.startswith("pio_set_input_sync_bypass"):
                if "with_mask" in call and len(args) == 3:
                    data, mask = (value(a, "sync_mask") for a in args[1:])
                    if mask is None:
                        bypass = (1 << 30) - 1
                    else:
                        bypass = (bypass & ~mask) | (mask if data is None else data & mask)
                else:
                    bypass = (1 << 30) - 1
            elif call.startswith(("pio_sm_exec", "pio_sm_set_")):
                issue("sdk", line, f"Review host operation {call} before porting")
        for pos in sorted(calls):
            issue(
                "sdk",
                start + code.count("\n", 0, pos),
                "Setup call outside a recognized straight-line statement",
            )
        if active and not enabled and last and code[last:hi].strip():
            stop("Unmodeled trailing statement in startup")
    return sequence, bypass, unknown


def configure(p, blocks, overrides, issue, symbols):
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
    sequence, bypass, unknown = sdk_values(p, blocks, put, issue, overrides, symbols)
    c["sync_bypass"] = bool(bypass)
    for key, value in overrides.items():
        if key == "params":
            continue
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
    if "sync_mask" in overrides:
        c["sync_bypass"] = bool(c["sync_mask"])
    elif "sync_bypass" in overrides:
        c["sync_mask"] = (1 << 30) - 1 if c["sync_bypass"] else 0
    else:
        c["sync_mask"] = bypass & ((1 << 30) - 1)
    windows, deferred, tx = startup.execute(p, sequence, c, overrides, issue)
    if c.get("initial_osr") is None:
        c.pop("initial_osr", None)
    missing_params = sorted(
        {
            name
            for key, names in unknown.items()
            if key not in overrides
            and not (key == "clkdiv" and "sm_hz" in overrides)
            and not (key == "sync_mask" and "sync_bypass" in overrides)
            and (c.get(key) is None or key in ("sync_mask", "startup", "enable"))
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
