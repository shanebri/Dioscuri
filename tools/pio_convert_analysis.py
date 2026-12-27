"""Control-flow checks on the unexpanded RP2040 program."""


def flow(p, code, c, issue):
    """Build a sound overapproximation. Track the ISR bit width for jump tables.

    OUT ISR,n bounds ISR to n bits. Left IN grows that bound, and right
    IN can set bit 31. At joins use the maximum of all incoming bounds.
    """
    edges = [set() for _ in code]
    entry = c["entry"]
    work = [(entry, c["initial_isr"].bit_length())]
    widths = [-1] * len(code)
    origin = max(0, p.meta["origin"])
    while work:
        pc, width = work.pop()
        if width <= widths[pc]:
            continue
        widths[pc] = width
        ins, line = code[pc], p.lines[pc]
        if ins.op == 0:
            edges[pc].add(ins.idx)
        if ins.pc_write:
            if ins.op == 3:
                bits = ins.idx or 32
            elif ins.idx == 6:
                bits = width
            elif ins.idx == 3:
                bits = 0
            else:
                bits = 32
            if bits > 5 or origin or (1 << bits) > len(code):
                issue("pc_range", line, "Computed PC may set bit 5 or leave loaded memory")
            edges[pc].update(range(min(len(code), 1 << bits)))
        elif ins.op != 0 or ins.sel:
            edges[pc].add(p.meta["wrapTarget"] if pc == p.meta["wrap"] else pc + 1)
        if ins.op == 3 and ins.sel == 6:
            width = ins.idx or 32
        elif ins.op == 2:
            width = min(32, width + (ins.idx or 32)) if not c["in_right"] else 32
        elif ins.op == 5 and ins.sel == 6:
            width = 0 if ins.idx == 3 else 32
        for dest in edges[pc]:
            if dest >= len(code):
                issue("target", line, "Control flow leaves loaded instructions")
            else:
                work.append((dest, width))
    return [e & set(range(len(code))) for e in edges]


def autopull(p, code, edges, c, issue):
    """Track logical usage, ignoring speculative refills until a PULL or OUT.

    At threshold, the RP may already hold the next word, or it may be
    empty. Below threshold the two OSRs and shift counts must agree.
    """
    threshold = c["pull_threshold"]
    refill = None
    seen = set()
    work = [(c["entry"], 32)]
    while work:
        pc, count = work.pop()
        if (pc, count) in seen:
            continue
        seen.add((pc, count))
        i, line = code[pc], p.lines[pc]
        empty = count >= threshold
        if i.op == 4 and i.arg & 128:
            if empty:
                count = 0
        else:
            if empty:
                refill = refill or line
            if i.op == 3:
                count = min(32, (0 if empty else count) + (i.idx or 32))
                if count >= threshold:
                    refill = refill or line
            elif i.op == 5 and i.sel == 7:
                if empty:
                    issue("osr_overwrite", line, "MOV OSR may discard a prefetched TX word")
                count = 0
        work.extend((dest, count) for dest in edges[pc])
    # A permanent sink with no consumer could retain an extra physical
    # pop forever, even at the end of a finite, fully serviced stream.
    consumers = {pc for pc, i in enumerate(code) if i.op == 3 or i.op == 4 and i.arg & 128}
    while more := {pc for pc, successors in enumerate(edges) if successors & consumers} - consumers:
        consumers.update(more)
    for pc, count in sorted(seen):
        if count >= threshold and pc not in consumers:
            issue("unused_refill", p.lines[pc], "Background TX refill has no reachable consumer")
    for line, i in zip(p.lines, code):
        if i.op == 5 and i.arg & 7 == 7 or i.op == 2 and i.sel == 7 or i.op == 0 and i.sel == 7:
            issue("osr_observer", line, "OSR read or !OSRE may observe a background pull")
    return refill


def fifos(p, code, edges, c, locations, issue, require):
    join = c["fifo_join"]
    line = locations.get("fifo_join", p.line)
    refill = autopull(p, code, edges, c, issue) if c["autopull"] else None
    if refill or join == "tx":
        require("tx_service", refill or line, "Keep TX supplied within the four-word FIFO depth")
    if join == "rx":
        require("rx_service", line, "Drain RX within four words")
        if c["autopull"]:
            issue("fifo_join", line, "RX join disables TX needed for autopull")
    for line, i in zip(p.lines, code):
        pull = i.op == 4 and i.arg & 128
        push = i.op == 4 and not pull
        if join == "rx" and pull:
            issue("fifo_join", line, "RX join disables TX needed by PULL")
        if join == "tx" and (push or i.op == 2 and c["autopush"]):
            issue("fifo_join", line, "TX join disables RX needed by PUSH or autopush")
        if i.op == 4 and not i.arg & 32 and (join != "none" or refill or pull and c["autopull"]):
            issue("nonblocking", line, "Nonblocking FIFO operation may substitute X or lose a word")
    return bool(refill)


def interrupts(p, code, edges, c, peers, issue, require):
    """Prove local pairing, including both sides of branches and pending loops."""
    roles = {int(k): v for k, v in c["irq_roles"].items()}
    for flag in sorted({i.arg & 7 for i in code if i.irq}):
        uses = {pc for pc, i in enumerate(code) if i.irq and i.arg & 7 == flag}
        if uses & peers or roles.get(flag) == "cross_sm":
            roles[flag] = "cross_sm"
            for pc in sorted(uses):
                name = "Relative IRQ" if code[pc].arg & 16 else f"IRQ {flag}"
                issue("cross_sm", p.lines[pc], f"{name} requires another SM or may be shared")
            continue
        visited, active = set(), set()
        external = set()

        def visit(pc, pending):
            state = (pc, pending)
            if state in active and pending is not None:
                external.add(pending)
            if state in visited:
                return
            active.add(state)
            visited.add(state)
            if pc in uses:
                ins = code[pc]
                if ins.op == 1:
                    if bool(ins.arg & 128) != (pending is not None):
                        external.add(pc)
                    pending = None
                elif ins.sel == 1:
                    external.add(pc)
                elif ins.sel == 2:
                    if pending is None:
                        external.add(pc)
                    pending = None
                else:
                    if pending is not None:
                        external.add(pending)
                    pending = pc
            for dest in edges[pc]:
                visit(dest, pending)
            active.remove(state)

        visit(c["entry"], None)
        external.update(uses - {pc for pc, _ in visited})
        if not any(code[pc].op == 6 and code[pc].sel == 0 for pc in uses):
            external.update(pc for pc in uses if code[pc].op == 1)
        if external or roles.get(flag) == "host":
            roles[flag] = "host"
            require("irq_service", p.lines[min(external or uses)], f"Poll, set or clear local IRQ {flag}")
    return roles
