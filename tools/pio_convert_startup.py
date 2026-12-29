"""Fold stopped-SM setup and construct the one-shot prefix of a runnable image."""

from dataclasses import dataclass, replace

if __package__:
    from .pio_convert_c import Unknown
    from .pio_convert_frontend import Instruction, decode
else:
    from pio_convert_c import Unknown
    from pio_convert_frontend import Instruction, decode

MASK = (1 << 32) - 1


def execute(p, sequence, c, overrides, issue, sources, unknown):
    ss = p.meta["sideset"]
    origin = max(0, p.meta["origin"])
    windows = {}
    tx = []
    deferred = None
    regs = {1: 0, 2: 0, 3: 0, 6: 0, 7: 0}
    cin, cout = 0, 32

    def write(group, direction, data):
        key = "initial_dirs" if direction else "initial_pins"
        first, prev = windows.get(group, (line, False))
        windows[group] = (first, direction or prev)
        base = c.get(group + "_base")
        count = ss["size"] - ss["optional"] if group == "side" else c.get("set_count")
        if key not in overrides and base is not None and count and c[key] is not None:
            mask = ((1 << count) - 1) << base
            c[key] = (c[key] & ~mask) | ((data << base) & mask)

    for index, (loc, action, word) in enumerate(sequence):
        line = loc.line
        last = index == len(sequence) - 1
        if action == "restart":
            regs[6], cin, cout = 0, 0, 32
            continue
        if action == "clear_fifos":
            tx.clear()
            continue
        if action in ("initial_pins", "initial_dirs"):
            mask, data = word
            if action not in overrides and c[action] is not None:
                c[action] = (c[action] & ~mask) | data
            continue
        if action == "put":
            if len(tx) >= (8 if c["fifo_join"] == "tx" else 0 if c["fifo_join"] == "rx" else 4):
                issue("startup_fifo", line, "Startup TX FIFO unavailable or full")
                break
            tx.append(word)
            continue
        # Data can stay symbolic. Instruction class, side effects, counts
        # and FIFO service must be known, even with register overrides.
        if action == "set_unknown":
            dest, data = word
            word = 0xE000 | (dest << 5)
        i = decode(word, ss)
        key = {1: "initial_x", 2: "initial_y", 6: "initial_isr", 7: "initial_osr"}.get(i.sel)
        if i.op == 4:
            key = "initial_osr"
        if i.op == 0:
            key = "entry"
        if i.op == 7 and i.sel in (0, 4):
            key = "initial_pins" if i.sel == 0 else "initial_dirs"
        if not i.legal():
            issue("startup", line, "Reserved setup instruction")
            break
        if i.op == 1 and not i.irq and last:
            deferred = (line, i)
            break
        if i.op == 4 and i.arg & 128 and (i.arg & 32 or tx):
            if c["fifo_join"] == "rx":
                issue("startup_fifo", line, "PULL uses disabled TX queue")
                break
            skip = (i.arg & 64 or c["autopull"]) and cout < (c["pull_threshold"] or 32)
            if not skip and not tx:
                if last:
                    deferred = (line, i)
                else:
                    issue("startup", line, "Blocked PULL must be the final setup operation")
                break
            if not skip:
                regs[7], cout = tx.pop(0), 0
        elif i.op == 7:
            if i.sel in (0, 4):
                write("set", i.sel == 4, i.idx)
            else:
                regs[i.sel] = data if action == "set_unknown" else i.idx
        elif i.op == 5 and i.sel in (1, 2, 6, 7) and (i.idx & 7) in regs:
            if i.sel == 7 and c["autopull"] and tx and cout >= (c["pull_threshold"] or 32):
                issue("startup_fifo", line, "MOV OSR could discard a stopped-SM refill")
                break
            value = regs[i.idx & 7]
            if isinstance(value, Unknown):
                pass
            elif i.idx & 8:
                value ^= MASK
            elif i.idx & 16:
                value = int(f"{value:032b}"[::-1], 2)
            regs[i.sel] = value
            if i.sel == 6:
                cin = 0
            if i.sel == 7:
                cout = 0
        elif i.op == 3 and i.sel in (1, 2, 3, 6):
            if c["autopull"] and cout >= (c["pull_threshold"] or 32):
                issue("startup", line, "Pre-enable OUT may stall for autopull")
                break
            n = i.idx or 32
            if isinstance(regs[7], Unknown):
                data = regs[7]
                if n == 32:
                    regs[7] = 0
            elif c["out_right"]:
                regs[7], data = divmod(regs[7], 1 << n)
            else:
                data, regs[7] = divmod(regs[7] << n, 1 << 32)
            if i.sel != 3:
                regs[i.sel] = data
            cout = min(32, cout + n)
            if i.sel == 6:
                cin = n
        elif i.op == 0 and i.sel == 0:
            if not 0 <= i.idx - origin < len(p.words):
                issue("startup", line, "Setup JMP leaves loaded instructions")
                break
            if "entry" not in overrides:
                c["entry"] = i.idx - origin
        else:
            issue("startup", line, "Unsupported or non-final blocking startup instruction")
            break
        if key and i.op in (0, 3, 4, 5, 7) and key not in overrides:
            sources[key] = loc.record()
        if i.delay:
            issue("startup", line, "Delay on a folded instruction requires review")
            break
        if i.side is not None:
            write("side", ss["pindirs"], i.side)
        if c["autopull"] and cout >= (c["pull_threshold"] or 32) and tx:
            issue("startup_fifo", line, "Background refill during stopped setup is ambiguous")
            break
    if sequence:
        for dest, key in ((1, "initial_x"), (2, "initial_y"), (6, "initial_isr"), (7, "initial_osr")):
            if key not in overrides and (dest != 7 or cout == 0):
                value = regs[dest]
                if isinstance(value, Unknown):
                    unknown.setdefault("startup", set()).update(value.names)
                    issue("startup", sequence[-1][0].line, "Unknown startup data for " + key)
                    sources.pop(key, None)
                else:
                    c[key] = value
        if cout == 32 and regs[7] and "initial_osr" not in overrides:
            issue("startup_count", sequence[-1][0].line, "Restart retains OSR data at the empty count")
        if cin or cout not in (0, 32):
            issue(
                "startup_count", sequence[-1][0].line, f"Cannot preload ISR count {cin} or OSR count {cout}"
            )
        if any(isinstance(v, Unknown) for v in tx):
            for v in tx:
                if isinstance(v, Unknown):
                    unknown.setdefault("startup", set()).update(v.names)
            issue("startup_fifo", sequence[-1][0].line, "Unknown startup data remains queued in TX")
            tx.clear()
        if len(tx) > 4:
            issue("startup_fifo", sequence[-1][0].line, "Remaining TX data exceeds four words")
    return windows, deferred, tx


@dataclass(frozen=True)
class Jump(Instruction):
    """An IR branch can name a shifted source slot beyond the five-bit field."""

    destination: int = 0

    @property
    def idx(self):
        return self.destination


def prepare(p, code, c, deferred, issue, report):
    """Prefix a one-shot operation outside wrap. Preserve all body destinations."""
    entry = c["entry"]
    preload = any(c[k] for k in ("initial_x", "initial_y", "initial_isr")) or "initial_osr" in c
    prefix = []
    order = list(range(len(code)))
    line = p.line
    if deferred:
        line, ins = deferred
        prefix = [ins]
        if entry:
            if ins.delay:
                prefix = [replace(ins, delay=ins.delay - 1), Instruction(0, entry)]
            elif (p.meta["wrapTarget"], p.meta["wrap"]) == (0, len(code) - 1):
                # One circular fall-through chain. Cut it at the requested
                # entry so the startup word still falls directly into it.
                order = order[entry:] + order[:entry]
            else:
                issue("startup_layout", line, "No delay for a jump or full wrap for direct startup")
                return p, code, 0
    elif preload and entry:
        prefix = [Instruction(0, entry)]
    if preload and p.meta["origin"] > 0:
        issue("preload", p.line, "Register preload requires reset PC 0 for RESUME")
    if not prefix:
        return p, code, 0
    if ".origin" in p.locations or p.address_data or any(i.pc_write or i.exec for i in code):
        issue(
            "startup_layout",
            line,
            "Startup insertion invalidates fixed origin, address data or computed jumps",
        )
        return p, code, 0
    count = len(prefix)
    positions = {old: n + count for n, old in enumerate(order)}

    def moved(address):
        return positions.get(address, address + count)

    meta = dict(p.meta, wrap=p.meta["wrap"] + count, wrapTarget=p.meta["wrapTarget"] + count)
    p = replace(
        p,
        meta=meta,
        lines=[line] * count + [p.lines[pc] for pc in order],
        labels={k: moved(v) for k, v in p.labels.items()},
    )
    code = [
        Jump(0, i.arg, i.delay, i.side, moved(i.idx)) if i.op == 0 else i
        for i in prefix + [code[pc] for pc in order]
    ]
    c["entry"] = 0
    report["startup"] = dict(
        line=line,
        kind=("wait" if deferred[1].op == 1 else "pull") if deferred else "jmp",
        body_entry=entry,
        body_order=order,
    )
    issue(
        "startup_word", line, "One-shot " + report["startup"]["kind"].upper() + " before entry", "converted"
    )
    return p, code, count


def invert(p, code, c, issue, initial_windows):
    mask = c["output_invert"]
    if not mask:
        return code
    ss = p.meta["sideset"]

    def group(name, width):
        base = c.get(name + "_base")
        return ((1 << width) - 1) << base if base is not None and width else 0

    side = group("side", ss["size"] - ss["optional"]) if ss and not ss["pindirs"] else 0
    set_pins = group("set", c.get("set_count"))
    out = group("out", c.get("out_count"))
    allowed = (set_pins if "set" in initial_windows else 0) | (side if "side" in initial_windows else 0)
    for i, line in zip(code, p.lines):
        if i.side is not None:
            allowed |= side
        if (i.op, i.sel) == (7, 0):
            allowed |= set_pins
        if (i.op, i.sel) in ((3, 0), (5, 0)) and out & mask:
            issue("output_invert", line, "Cannot invert OUT or MOV data")
        if (
            (i.op, i.sel) == (3, 4)
            and out & mask
            or (i.op, i.sel) == (7, 4)
            and set_pins & mask
            or ss
            and ss["pindirs"]
            and mask & group("side", ss["size"] - ss["optional"])
        ):
            issue("output_invert", line, "Direction writes cannot implement output inversion")
    if mask & ~allowed or mask & c["open_drain"] or mask & ~c["initial_dirs"]:
        issue("output_invert", p.line, "Inversion requires an exclusively SET or side-set driven output")
    c["initial_pins"] ^= mask
    result = []
    for i in code:
        if i.side is not None and side:
            i = replace(i, side=i.side ^ ((mask & side) >> c["side_base"]))
        if (i.op, i.sel) == (7, 0) and set_pins:
            i = replace(i, arg=i.arg ^ ((mask & set_pins) >> c["set_base"]))
        result.append(i)
    issue("inverted", p.line, f"Inverted SET or side-set outputs for GPIO mask {mask:#x}", "converted")
    return result
