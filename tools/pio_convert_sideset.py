"""Lower RP side-set groups before encoding. All addresses here are image offsets."""

from dataclasses import dataclass, replace

if __package__:
    from .pio_convert_frontend import Instruction
    from . import pio_convert_config as config
else:
    from pio_convert_frontend import Instruction
    import pio_convert_config as config


@dataclass
class Plan:
    hardware: int
    order: list
    clear: list
    rules: list
    words: list
    source: list
    starts: list
    targets: dict
    bottom: int
    top: int
    entry: int
    routing: tuple | None = None

    def report(self, p):
        return dict(
            hardware_bit=self.hardware,
            set_bits=self.order,
            out_clear_bits=self.clear,
            added_words=len(self.words) - len(p.words),
            lines=[
                dict(line=line, bits={str(bit): rule for bit, rule in row.items()})
                for line, row in zip(p.lines, self.rules)
            ],
        )


class Refusal(Exception):
    def __init__(self, pc, bit, reason):
        self.pc, self.bit, self.reason = pc, bit, reason
        super().__init__(reason)


def _incoming(code, edges, c, initial):
    """Correlate side values and logical OUT counts on every incoming edge.

    At most 32 PCs x 32 side values x 33 counts. Keeping the correlation
    matters for C: a stalled OUT cannot clear a high side pin until retirement.
    """
    incoming = [set() for _ in code]
    may_stall = [set() for _ in code]
    visited = set()
    work = [(c["entry"], initial, 0 if "initial_osr" in c else 32)]
    while work:
        pc, state, count = work.pop()
        if (pc, state, count) in visited:
            continue
        visited.add((pc, state, count))
        incoming[pc].add(state)
        i = code[pc]
        if c["autopull"]:
            empty = count >= c["pull_threshold"]
            if i.op == 3:
                if empty:
                    may_stall[pc].add(state)
                count = min(32, (0 if empty else count) + (i.idx or 32))
            elif (i.op == 4 and i.arg & 128 and empty) or (i.op == 5 and i.sel == 7):
                count = 0
        work.extend((dest, state if i.side is None else i.side, count) for dest in edges[pc])
    return incoming, may_stall


def _movable(i, c):
    if i.exec or i.pc_write:
        return False
    if i.op == 0:
        return i.sel != 6
    if i.op == 2:
        return i.sel != 0 and not c["autopush"]
    if i.op == 3:
        return i.sel not in (0, 4)
    if i.op == 4:
        return bool(i.arg & 128 and i.arg & 32)
    if i.op == 5:
        return i.sel != 0 and i.arg & 7 not in (0, 5)
    return i.op == 7 and i.sel in (1, 2)


def _classify(p, code, edges, c, incoming, may_stall, hardware, bits):
    rules, clear = [], set()
    for pc, i in enumerate(code):
        row = {}
        for bit in bits:
            if bit == hardware:
                continue
            if i.side is None or all(not (v ^ i.side) & (1 << bit) for v in incoming[pc]):
                row[bit] = "hold"
            elif i.op == 5 and i.arg == 0x42:
                row[bit] = "A"
            elif i.op == 3 and i.sel == 0:
                if p.meta["sideset"]["pindirs"]:
                    raise Refusal(pc, bit, "OUT PINS cannot clear directions")
                if i.side & 1 << bit:
                    raise Refusal(pc, bit, "OUT can only clear a side bit")
                if any(state & 1 << bit for state in may_stall[pc]):
                    raise Refusal(pc, bit, "a stalled OUT cannot clear the pin on its first tick")
                clear.add(bit)
                row[bit] = "C"
            elif i.delay and _movable(i, c):
                row[bit] = "B"
            elif i.op == 0 and i.sel in (2, 4) and i.idx == pc and not i.delay:
                previous = {j for j, dest in enumerate(edges) if pc in dest} - {pc}
                if not pc or previous != {pc - 1} or pc == c["entry"] or code[pc - 1].op == 0:
                    raise Refusal(pc, bit, "loop needs a unique preceding fall-through and no direct entry")
                row[bit] = "D"
            else:
                why = "operation cannot move" if not _movable(i, c) else "no spare delay"
                raise Refusal(pc, bit, f"{i.text().strip()} has no carrier ({why})")
        rules.append(row)
    for bit in sorted(clear):
        for pc, i in enumerate(code):
            if (i.op, i.sel) in ((5, 0), (3, 4)):
                raise Refusal(pc, bit, "MOV PINS or OUT PINDIRS also uses the widened window")
            if (i.op, i.sel) == (3, 0):
                if not c.get("out_count") or (i.idx or 32) > c["out_count"]:
                    raise Refusal(pc, bit, "OUT exceeds the original pin group")
                if i.side is None or i.side & 1 << bit:
                    raise Refusal(pc, bit, "every OUT PINS must specify zero for the widened bit")
                rules[pc][bit] = "C"
    return rules, sorted(clear)


def _verify_graph(p, code, edges, c, plan, mapping, regs, initial):
    """Bounded proof on the *arranged* graph, including rotation and D clones.

    A state at a source instruction boundary consists of an image address
    and the preceding side latch (at most 64 x 32 states). Explore BOTH
    outcomes of every conditional JMP. Consume exactly one source instruction's
    budget, requiring the desired latch on the first and every subsequent
    tick. The mapped successor must be a source edge. D's two initial SETs
    intentionally reach distinct subsets of the loop's successors.

    A stall repeats the same idempotent side write before starting the delay.
    C separately excludes changed lanes on possibly stalled OUTs. B can stall
    only on TX, after the SET has already established the full latch. The
    T-2 decrement for D is after the predecessor retires, so stalls cannot
    advance it. No other writer overlaps this group.
    """
    route = regs["ROUTE"]
    direction = p.meta["sideset"]["pindirs"]
    ports = [mapping[c["side_base"] + bit]["output"] for bit in range(len(plan.order) + 1)]
    latch = regs["DIRS" if direction else "PINS"]
    start = sum(((latch >> port) & 1) << bit for bit, port in enumerate(ports))
    if start != initial or plan.source[plan.entry] != c["entry"]:
        raise Refusal(c["entry"], 0, "entry state differs after routing")

    def written(i, state, pc):
        for bit, port in enumerate(ports):
            value = state >> bit & 1
            if i.op == 7 and i.sel == (4 if direction else 0):
                lane = port - (route >> 9 & 15)
                if 0 <= lane < (route >> 13 & 15):
                    value = i.idx >> lane & 1
            if (i.op, i.sel) == (3, 0) and not direction:
                lane = port - (route >> 1 & 15)
                if 0 <= lane < (route >> 5 & 15):
                    if lane < (i.idx or 32):
                        raise Refusal(pc, bit, "OUT data would overwrite a side pin")
                    value = 0
            if i.side is not None and (route >> 20 & 15) == port and bool(route >> 27 & 1) == direction:
                value = i.side
            state = (state & ~(1 << bit)) | (value << bit)
        return state

    work = [(plan.entry, start)]
    seen = set()
    reached = [set() for _ in code]
    while work:
        at, state = work.pop()
        if (at, state) in seen:
            continue
        seen.add((at, state))
        pc = plan.source[at]
        original = code[pc]
        desired = state if original.side is None else original.side
        paths = [(at, original.delay + 1, state)]
        while paths:
            offset, ticks, actual = paths.pop()
            i = plan.words[offset]
            actual = written(i, actual, pc)
            if actual != desired:
                raise Refusal(pc, (actual ^ desired).bit_length() - 1, "routed side value failed edge proof")
            ticks -= i.delay + 1
            if ticks < 0:
                raise Refusal(pc, plan.order[0], "rewrite overran source delay")
            fall = plan.bottom if offset == plan.top else offset + 1
            dests = [fall] if i.op != 0 or i.sel else []
            if i.op == 0:
                dests.append(plan.targets[offset])
            for dest in dests:
                if dest not in range(len(plan.words)):
                    raise Refusal(pc, plan.order[0], "rewritten path leaves the image")
                if ticks:
                    paths.append((dest, ticks, actual))
                else:
                    successor = plan.source[dest]
                    if successor not in edges[pc]:
                        raise Refusal(pc, plan.order[0], "rewritten path reaches the wrong source line")
                    reached[pc].add(successor)
                    work.append((dest, actual))
    for pc, successors in enumerate(edges):
        if successors != reached[pc]:
            raise Refusal(pc, plan.order[0], "rewritten graph lost a source edge")


def _build(p, code, edges, c, incoming, may_stall, hardware, bits):
    rules, clear = _classify(p, code, edges, c, incoming, may_stall, hardware, bits)
    order = clear + [b for b in bits if b != hardware and b not in clear]
    parts, loops = [], {}
    for pc, i in enumerate(code):
        side = None if i.side is None else i.side >> hardware & 1
        op = replace(i, side=side)
        part = [op]
        action = set(rules[pc].values()) - {"hold", "C"}
        if action:
            value = sum(((i.side >> bit) & 1) << lane for lane, bit in enumerate(order))
            write = Instruction(7, (128 if p.meta["sideset"]["pindirs"] else 0) | value, side=side)
            # SET writes the entire packed window, including unchanged lanes.
            rules[pc] = dict.fromkeys(order, next(iter(action)))
            if "A" in action:
                part = [replace(write, delay=i.delay)]
            elif "B" in action:
                part = [write, replace(i, delay=i.delay - 1, side=None)]
            else:
                loops[pc] = write
        parts.append(part)
    return _arrange(p, code, c, parts, loops, hardware, order, clear, rules)


def _arrange(p, code, c, parts, loops, hardware, order, clear, rules):
    n = len(code)
    bottom, top = p.meta["wrapTarget"], p.meta["wrap"]
    sequence = list(range(n))
    preload = any(c[k] for k in ("initial_x", "initial_y", "initial_isr")) or "initial_osr" in c
    words, source, targets, labels = [], [], {}, {}

    def emit(pc, ins, target=None):
        if target is not None:
            targets[len(words)] = target
        words.append(ins)
        source.append(pc)

    def fallthrough(pc):
        return bottom if pc == top else pc + 1

    # A free slot before the successor can be used if the preceding
    # instruction cannot fall into it. Branch and wrap labels bypass it.
    for pc in sequence:
        for loop, write in loops.items():
            free = (pc == 0 and not preload) or (
                pc > 0 and (pc - 1 == top or code[pc - 1].op == 0 and not code[pc - 1].sel)
            )
            if fallthrough(loop) == pc and free:
                labels["zero", loop] = len(words)
                emit(loop, write)
        if pc in loops:
            bit = next(b for b, v in rules[pc].items() if v == "D")
            if source[-1] != pc - 1 or words[-1].delay < 2 or pc - 1 == top:
                raise Refusal(pc, bit, "loop entry needs two spare predecessor ticks")
            # T-2 tests old X/Y and decrements even for zero. At T-1 the
            # taken arm executes NOP, the other jumps to the second SET.
            words[-1] = replace(words[-1], delay=words[-1].delay - 2)
            emit(pc, Instruction(0, code[pc].sel << 5), ("nop", pc))
            emit(pc, Instruction(0, 0), ("zero", pc))
            labels["nop", pc] = len(words)
            emit(pc, Instruction(5, 0x42))
            emit(pc, loops[pc])
        labels[pc] = len(words)
        for i in parts[pc]:
            emit(pc, i, i.idx if i.op == 0 else None)
        if pc == top:
            wrap = len(words) - 1
    for pc, write in loops.items():
        if ("zero", pc) in labels:
            continue
        succ = fallthrough(pc)
        if (
            succ >= n
            or succ in loops
            or succ + 1 in loops
            or len(parts[succ]) != 1
            or parts[succ][0].op == 0
            or not parts[succ][0].delay
            or fallthrough(succ) >= n
        ):
            bit = next(b for b, v in rules[pc].items() if v == "D")
            raise Refusal(pc, bit, "zero path lacks a fall-through or duplicable delayed successor")
        labels["zero", pc] = len(words)
        emit(pc, write)
        op = parts[succ][0]
        emit(succ, replace(op, delay=op.delay - 1))
        emit(succ, Instruction(0, 0), fallthrough(succ))
    origin = max(0, p.meta["origin"])
    if len(words) != n and (".origin" in p.locations or p.address_data):
        raise Refusal(0, order[0], "insertion invalidates fixed-origin or address-dependent code")
    if origin + len(words) > 64:
        raise Refusal(source[64 - origin], order[0], "expanded image exceeds 64 words")
    for index, label in targets.items():
        if label not in labels or (origin + index) // 32 != (origin + labels[label]) // 32:
            raise Refusal(source[index], order[0], "branch crosses a page or leaves the image")
        targets[index] = labels[label]
    return Plan(
        hardware,
        order,
        clear,
        rules,
        words,
        source,
        [labels[j] for j in range(n)],
        targets,
        labels[bottom],
        wrap,
        labels[c["entry"]],
    )


def search(p, code, edges, c, missing, initial_windows, issue, require, *, startup_pull=False):
    ss = p.meta["sideset"]
    width = ss["size"] - ss["optional"]
    bits = range(width)
    base = c.get("side_base")

    def fail(pc, bit, why):
        issue("side_width", p.lines[pc], f"Side-set bit {bit}: {why}")

    if base is None or base + width > 30 or width < 2:
        fail(0, 0, "missing or invalid side-set window")
        return None
    if "set" in initial_windows:
        fail(0, 0, "host SET already uses the pin window")
        return None
    for pc, i in enumerate(code):
        if i.op == 7 and i.sel in (0, 4):
            fail(pc, 0, "program already uses SET pins or directions")
            return None
        if i.exec or i.pc_write:
            fail(pc, 0, "injected or computed control flow is unproven")
            return None
        if (i.op, i.sel) in ((3, 0), (3, 4), (5, 0)) and c.get("out_base") is not None:
            for bit in bits:
                if base + bit in range(c["out_base"], c["out_base"] + (c.get("out_count") or 0)):
                    fail(pc, bit, "overlap with the OUT group")
                    return None
    initial = c["initial_dirs" if ss["pindirs"] else "initial_pins"] >> base & ((1 << width) - 1)
    incoming, may_stall = _incoming(code, edges, c, initial)
    choices, failures = [], []
    for hardware in bits:
        try:
            plan = _build(p, code, edges, c, incoming, may_stall, hardware, bits)
            # A one-shot PULL has a stronger requirement than an in-loop
            # service condition. B would shorten the delay *after* release
            # by one for an initially empty TX FIFO. Try the next assignment.
            if startup_pull and "B" in plan.rules[0].values():
                bit = next(b for b, rule in plan.rules[0].items() if rule == "B")
                raise Refusal(0, bit, "moving startup PULL shortens the delay after a stall")
            errors = []
            mapping, waits, regs = config.route(
                p, code, c, missing.copy(), lambda *args: errors.append(args), initial_windows, plan
            )
            if errors:
                raise Refusal(0, plan.order[0], errors[0][2])
            if "ROUTE" not in regs:
                raise Refusal(0, plan.order[0], "incomplete pin mapping")
            _verify_graph(p, code, edges, c, plan, mapping, regs, initial)
            plan.routing = mapping, waits, regs
            choices.append(plan)
        except Refusal as error:
            failures.append(error)
    if not choices:
        for error in failures:
            fail(error.pc, error.bit, error.reason)
        return None
    plan = min(choices, key=lambda plan: (len(plan.words), len(plan.clear), plan.hardware))
    issue(
        "side_lowered",
        p.locations[".side_set"],
        f"Hardware side-set bit {plan.hardware}, {len(plan.words) - len(code)} added words",
        "converted",
    )
    for pc, row in enumerate(plan.rules):
        if "B" in row.values() and code[pc].op in (3, 4):
            require("tx_service", p.lines[pc], "Keep TX supplied for the operation moved one tick later")
            for line, i in zip(p.lines, code):
                if i.op == 4 and not i.arg & 32:
                    issue("nonblocking", line, "Nonblocking transfer can observe different FIFO service")
            break
    return plan
