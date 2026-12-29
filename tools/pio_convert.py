"""Convert RP2040 PIO v0 programs to single-engine Dioscuri 0x22 firmware."""

import argparse
from dataclasses import dataclass, replace
import json
from pathlib import Path
import sys

__all__ = ["parse", "convert", "convert_file", "Result", "translate_word"]

if __package__:
    from . import pio_convert_host as host_reader
    from . import pioasm, pio_convert_analysis as analysis, pio_convert_config as config
    from . import pio_convert_sideset as sideset
    from . import pio_convert_startup as startup
    from .pio_convert_frontend import Instruction, decode, parse, read_programs
else:
    import pioasm
    import pio_convert_host as host_reader
    import pio_convert_analysis as analysis
    import pio_convert_config as config
    import pio_convert_sideset as sideset
    import pio_convert_startup as startup
    from pio_convert_frontend import Instruction, decode, parse, read_programs


@dataclass
class Result:
    report: dict
    asm: str | None = None
    words: list[int] | None = None

    @property
    def verdict(self):
        return self.report["verdict"]

    @property
    def name(self):
        return self.report["name"]

    def write(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        name = self.name + (".forced" if self.report["forced"] else "")
        (directory / f"{name}.json").write_text(json.dumps(self.report, indent=2) + "\n")
        if self.asm is not None:
            (directory / f"{name}.asm").write_text(self.asm)
            (directory / f"{name}.hex").write_text("".join(f"{w:04X}\n" for w in self.words))


def _resolve_irq(i, sm):
    if i.op == 6 and i.arg & 64:
        i = replace(i, arg=i.arg & ~32)
    if i.irq and i.arg & 16:
        if sm is None or sm not in range(4):
            raise ValueError("relative IRQ requires SM number 0..3")
        return replace(i, arg=(i.arg & 0xE4) | ((i.arg + sm) & 3))
    return i


def translate_word(word, sideset=None, *, sm=None, gpio_map=None, in_base=None, pc_map=None, pc=None):
    """Encode one host-supplied EXEC word. Reject multiword or ambiguous operations.

    sideset uses pioasm JSON fields. Maps take *absolute* RP addresses / GPIOs
    to absolute Dioscuri addresses / input indices. pc is the post-EXEC PC.
    """
    ins = decode(word, sideset)
    if not ins.legal() or sideset and sideset["size"] - sideset["optional"] != 1:
        raise ValueError("reserved word or unsupported side-set")
    ins = _resolve_irq(ins, sm)
    if ins.op == 5 and ins.arg & 7 == 5 or ins.pc_write:
        raise ValueError("STATUS or computed PC requires review")
    if ins.op == 0:
        if pc not in range(64) or pc_map is None or ins.idx not in pc_map or not 0 <= pc_map[ins.idx] < 64:
            raise ValueError("missing EXEC jump mapping")
        target = pc_map[ins.idx]
        if target // 32 != pc // 32:
            raise ValueError("EXEC jump crosses page")
        ins = replace(ins, arg=(ins.arg & 224) | (target & 31))
    if ins.op == 1 and not ins.irq:
        if ins.sel & 1 and in_base is None:
            raise ValueError("relative WAIT needs IN base")
        pin = ins.idx + (in_base if ins.sel & 1 else 0)
        if pin not in range(30) or gpio_map is None or pin not in gpio_map or gpio_map[pin] not in range(6):
            raise ValueError("missing WAIT pin mapping")
        ins = replace(ins, arg=(ins.arg & 128) | gpio_map[pin])
    return pioasm.encode(ins.op, ins.arg, 0 if ins.exec else ins.delay, ins.side, bool(sideset))


def _split(i):
    """Only mandatory, one-value-bit side-set can need the extra word."""
    if i.delay <= 7:
        return [i]
    if i.op == 0:
        return [Instruction(5, 0x42, i.delay - 8, i.side), replace(i, delay=7, side=None)]
    return [replace(i, delay=7), Instruction(5, 0x42, i.delay - 8)]


def _execctrl(bottom, top, entry, side):
    return (
        (bottom & 31)
        | (top & 31) << 5
        | (entry & 31) << 10
        | int(side) << 15
        | (bottom >> 5) << 16
        | (top >> 5) << 17
        | (entry >> 5) << 18
    )


def _layout(p, code, c, waits, report, issue, plan=None):
    ss = p.meta["sideset"]
    enabled = bool(ss)
    origin = max(p.meta["origin"], 0)
    starts, expanded, source = [], [], []
    available = not (
        ss
        and ss["size"] - ss["optional"] != 1
        and not plan
        or "sm" in report["missing"]
        or any(r["code"] == "reserved" for r in report["reasons"])
    )
    sequence = (
        zip(p.lines, code) if not plan else ((p.lines[pc], i) for pc, i in zip(plan.source, plan.words))
    )
    for line, i in sequence:
        starts.append(origin + len(expanded))
        if i.exec:
            issue("exec_data", line, "EXEC data needs host instruction translation")
            if i.delay:
                i = replace(i, delay=0)
                issue("exec_delay", line, "Dropped ignored EXEC delay", "converted")
        if i.op == 5 and i.arg & 7 == 5:
            issue("status", line, "MOV STATUS returns different FIFO information")
        if i.op == 1 and not i.irq:
            if line in waits:
                i = replace(i, arg=(i.arg & 128) | waits[line])
            else:
                available = False
        if c["autopull"] and i.op == 4 and i.arg in (0x80, 0xA0):
            i = replace(i, arg=i.arg | 64)
            issue("barrier", line, "Rewrote autopull barrier as PULL IFEMPTY", "converted")
        if enabled and i.delay > 7:
            if i.op == 0 and i.sel == 6:
                issue("jmp_pin", line, "Cannot move JMP PIN sampling to split its delay")
                available = False
            elif i.pc_write:
                issue("pc_layout", line, "Computed PC cannot run a trailing delay word")
                available = False
            else:
                issue("split", line, f"Split {i.delay}-tick delay over two words", "converted")
        part = _split(i) if enabled else [i]
        expanded.extend(part)
        source.extend([line] * len(part))
    end = origin + len(expanded)
    if plan:
        starts = [origin + address for address in plan.starts]
    # Multi-bit plans have already passed the size and page checks.
    if end > 64:
        issue("size", p.line, "Expanded image exceeds 64 words")
        available = False
    if len(code) != len(expanded):
        if ".origin" in p.locations:
            issue("origin", p.locations[".origin"], "Insertion changes a fixed-origin layout")
        for line in sorted(p.address_data):
            issue("address", line, "Label used as data across an insertion")
        for i, line in zip(code, p.lines):
            if i.exec or i.pc_write:
                issue("pc_layout", line, "Insertion invalidates computed or injected jumps")
    report["layout"] = dict(
        origin=origin,
        addresses=starts,
        source_lines=source,
        labels={k: (starts[v] if v < len(starts) else end) for k, v in p.labels.items()},
        wrap_target=origin + plan.bottom if plan else starts[p.meta["wrapTarget"]],
        wrap=origin + plan.top if plan else (starts + [end])[p.meta["wrap"] + 1] - 1,
        entry=starts[c["entry"]],
    )
    targets = {}
    for index, i in enumerate(expanded):
        if i.op != 0:
            continue
        if not plan and i.idx >= len(starts):
            issue("target", source[index], "Control flow leaves loaded instructions")
            available = False
            continue
        target = origin + plan.targets[index] if plan else starts[i.idx]
        if (index + origin) // 32 != target // 32:
            issue("page", source[index], f"JMP from {index + origin} to {target} crosses page")
            available = False
        targets[index] = target
        expanded[index] = replace(i, arg=(i.arg & 224) | (target & 31))
    if not available:
        return None, None
    lines = [".sideset"] if enabled else []
    words = []
    for index, (i, line) in enumerate(zip(expanded, source)):
        label = f"L{index + origin}:" if index + origin in targets.values() else ""
        dest = f"L{targets[index]}" if index in targets else None
        lines.append(f"{label:<6} {i.text(dioscuri=True, target=dest):<36} ; source line {line}")
        words.append(pioasm.encode(i.op, i.arg, i.delay, i.side, enabled))
    asm = "\n".join(lines) + "\n"
    if pioasm.assemble(asm, imem64=True, origin=origin) != words:
        raise RuntimeError("internal assembly mismatch")
    return asm, words


def _lower(p, blocks, overrides, peers, force, symbols, assign):
    report = dict(
        name=p.name,
        line=p.line,
        verdict="unchanged",
        configuration="incomplete",
        missing=[],
        reasons=[],
        conditions=[],
        registers={},
        setup=[],
        pin_map={},
        forced=False,
        rate=None,
        firmware=False,
    )
    result = Result(report)
    order = ("unchanged", "converted", "needs_edits", "cannot_run")

    def issue(code, line, message, severity="needs_edits"):
        reason = dict(code=code, line=line, message=message, severity=severity)
        if reason not in report["reasons"]:
            report["reasons"].append(reason)
        if order.index(severity) > order.index(result.verdict):
            report["verdict"] = severity

    def require(code, line, message, **fields):
        if code not in ("irq_service", "host_exec") and any(
            item["code"] == code for item in report["conditions"]
        ):
            return
        report["conditions"].append(dict(code=code, line=line, message=message, **fields))

    for line, message in p.errors:
        issue("rp2350" if "RP2350" in message else "syntax", line, message)
    if p.meta["pioVersion"]:
        issue("rp2350", p.locations.get(".pio_version", p.line), "RP2350 PIO version is unsupported")
    if report["reasons"]:
        return result
    ss = p.meta["sideset"]
    instructions = [decode(w, ss) for w in p.words]
    for pc, (i, line) in enumerate(zip(instructions, p.lines)):
        if not i.legal():
            issue("reserved", line, "Reserved RP2040 encoding")
            # Keep the slot for other line diagnostics, but suppress all
            # firmware including --force for a reserved word.
            instructions[pc] = Instruction(5, 0x42)
    if not instructions or len(instructions) + max(p.meta["origin"], 0) > 32:
        issue("source_size", p.line, "Source image must fit RP2040 instruction memory")
        return result
    try:
        values, c, missing, locations, initial_windows, deferred, tx, missing_params = config.configure(
            p, blocks, overrides, issue, symbols, report, assign
        )
        report["rate"] = config.clock(values, locations, p, missing, issue)
    except (ValueError, ArithmeticError, TypeError, IndexError, RecursionError) as exc:
        issue("config", p.line, f"Invalid configuration ({exc})")
        return result
    report.update(config=values, initial_tx=tx, missing_params=missing_params)
    for key, address in (
        ("entry", c["entry"]),
        ("wrap", p.meta["wrap"]),
        ("wrap_target", p.meta["wrapTarget"]),
    ):
        if address not in range(len(instructions)):
            issue("boundary", p.locations.get("." + key, p.line), f"Invalid {key} address")
            return result
    for pc, (i, line) in enumerate(zip(instructions, p.lines)):
        if i.irq and i.arg & 16:
            if "sm" not in c and pc in peers:
                missing.add("sm")
                issue("relative", line, "Potential shared relative IRQ needs the RP2040 SM number")
            else:
                default = "sm" not in c
                sm = c.setdefault("sm", 0)
                values["sm"] = sm
                instructions[pc] = _resolve_irq(i, sm)
                note = " (default)" if default else ""
                issue(
                    "resolved",
                    line,
                    f"Resolved relative IRQ to {instructions[pc].arg & 7} on SM {sm}{note}",
                    "converted",
                )
        if i.op == 6 and i.sel == 3:
            issue("irq_clear", line, "Removed ignored WAIT bit from IRQ CLEAR", "converted")
            if not i.arg & 16:
                instructions[pc] = _resolve_irq(i, None)
    p, instructions, prefix = startup.prepare(p, instructions, c, deferred, issue, report)
    if prefix:
        body_order = report["startup"].pop("body_order")
        peers = {pc + prefix for pc, old in enumerate(body_order) if old in peers}
    instructions = startup.invert(p, instructions, c, issue, initial_windows)
    edges = analysis.flow(p, instructions, c, issue)
    refill = analysis.fifos(p, instructions, edges, c, locations, issue, require)
    analysis.input_timing(p, instructions, edges, c, report["rate"], issue, require)
    roles = analysis.interrupts(p, instructions, edges, c, peers, issue, require)
    report["interrupts"] = []
    for pc, (i, line) in enumerate(zip(instructions, p.lines)):
        if i.irq:
            flag = None if i.arg & 16 else i.arg & 7
            role = "cross_sm" if pc in peers else roles.get(flag, "local")
            report["interrupts"].append(dict(line=line, flag=flag, role=role))
    report["manual_barriers"] = (
        c["autopull"] and not refill and result.verdict in order[:2] and not any(i.exec for i in instructions)
    )
    plan = None
    if ss and ss["size"] - ss["optional"] != 1:
        plan = sideset.search(
            p,
            instructions,
            edges,
            c,
            missing,
            initial_windows,
            issue,
            require,
            startup_pull=bool(prefix and deferred and deferred[1].op == 4),
        )
        if plan:
            report["sideset"] = plan.report(p)
    # Reuse exactly the pin assignment and register values checked by the proof.
    mapping, waits, regs = (
        plan.routing if plan else config.route(p, instructions, c, missing, issue, initial_windows)
    )
    report["pin_map"] = mapping
    report["missing"] = sorted(missing)
    report["configuration"] = "incomplete" if missing else "complete"
    asm, words = _layout(p, instructions, c, waits, report, issue, plan)
    layout = report["layout"]
    if prefix:
        addresses = layout["addresses"]
        report["startup"]["addresses"] = list(range(addresses[0], addresses[prefix]))
        layout["addresses"] = [address for _, address in sorted(zip(body_order, addresses[prefix:]))]
        report["startup"]["entry"] = layout["addresses"][report["startup"]["body_entry"]]
    regs["EXECCTRL"] = _execctrl(layout["wrap_target"], layout["wrap"], layout["entry"], bool(ss))
    auto = c["autopull"] and not report["manual_barriers"]
    regs["SHIFTCTRL"] = (
        int(c["out_right"])
        | int(c["in_right"]) << 1
        | int(auto) << 2
        | int(c["autopush"]) << 3
        | (c["pull_threshold"] % 32) << 4
        | (c["push_threshold"] % 32) << 9
    )
    if missing & {"out_right", "in_right", "autopull", "autopush", "pull_threshold", "push_threshold"}:
        regs["SHIFTCTRL"] = None
    if "entry" in missing:
        regs["EXECCTRL"] = layout["entry"] = None
    regs["DIVIDER"] = report["rate"]["divider"] if report["rate"] else None
    preloads = {
        name: c["initial_" + name.lower()] for name in ("X", "Y", "ISR") if c["initial_" + name.lower()]
    }
    if "initial_osr" in c:
        preloads["OSR"] = c["initial_osr"]
    regs.update(preloads)
    report["registers"] = regs
    report["setup"] = [
        "Resolve all missing configuration and review diagnostics before loading.",
        "Reset and re-arm the bus. Select engine 0, stop both engines and release pads.",
        "Check reset levels before connecting loads. Dedicated outputs drive 0x01, pads are released.",
        "Verify engine 0 ownership and link off. Clear FIFOs and IRQs.",
        f"Load contiguous words at IMEM_ADDR={layout['origin']}.",
        "Write SHIFTCTRL, EXECCTRL, PINCTRL, ROUTE, FILTER and DIVIDER while stopped.",
        "Write PINS and OD before DIRS. Allow two core clocks for synchronized inputs.",
        "Prime TX as required. Service four-word FIFOs between SM ticks.",
        (
            f"Write {', '.join(preloads)} after reset, then issue RESUME at PC 0. START would clear preloads."
            if preloads
            else "Issue START to begin at ENTRY."
        ),
    ]
    if tx:
        report["setup"].insert(
            -2, "Prime TX first, in order: " + ", ".join(f"{word:#010x}" for word in tx) + "."
        )
    if deferred and deferred[1].op == 1:
        report["setup"].append(
            "An event that satisfies WAIT and ends before the engine starts is missed. Hold the level through startup and synchronization."
        )
    if report.get("startup", {}).get("kind") == "jmp":
        report["setup"].append("Allow one extra SM tick for the initial entry jump.")
    if c["open_drain"]:
        report["setup"].append("Fit pull-ups on open-drain pads. High data releases the line.")
    for flag, role in roles.items():
        if role == "host":
            report["setup"].append(
                f"Poll and service local IRQ {flag} via host IRQ/IRQ_SET. No interrupt pin."
            )
    for event in report["host_exec"]:
        word = event["word"]
        try:
            if word is None or not 0 <= word <= 65535:
                raise ValueError("unknown instruction")
            if word < 8192 and layout["wrap"] >= 32:
                raise ValueError("running JMP page is ambiguous")
            event["translated"] = translate_word(
                word,
                ss,
                sm=c.get("sm"),
                gpio_map={pin: port["input"] for pin, port in mapping.items()},
                in_base=c.get("in_base"),
                pc_map=dict(enumerate(layout["addresses"], layout["origin"])),
                pc=layout["origin"],
            )
            require(
                "host_exec",
                event["line"],
                "Port injected instruction " + event["instruction"],
                file=event["file"],
                word=word,
                translated=event["translated"],
            )
        except ValueError as exc:
            issue("sdk", event["line"], f"Untranslatable host EXEC ({exc})")
    if result.verdict not in order[:2]:
        report["conditions"].clear()
    report["setup"].extend(item["message"] for item in report["conditions"] if item["code"] == "input_timing")
    if words is not None and (result.verdict in order[:2] or force):
        report["forced"] = result.verdict not in order[:2]
        result.asm = ("; FORCED - unverified, see report\n" if report["forced"] else "") + asm
        result.words = words
        report["firmware"] = True
    return result


def _shared_flags(programs, configs):
    """A default SM cannot rule out a peer. Check every possible assignment."""
    owners = {}
    for index, p in enumerate(programs):
        cfg = configs.get(p.name)
        sm = cfg.get("sm") if isinstance(cfg, dict) else None
        for pc, word in enumerate(p.words):
            i = decode(word, p.meta["sideset"])
            if i.irq:
                for number in [sm] if type(sm) is int and sm in range(4) else range(4):
                    flag = _resolve_irq(i, number).arg & 7
                    owners.setdefault(flag, {}).setdefault(index, set()).add(pc)
    shared = [set() for p in programs]
    for group in owners.values():
        if len(group) > 1:
            for index, pcs in group.items():
                shared[index].update(pcs)
    return shared


def convert(text, configs=None, *, force=False, host=None, assign_pins=False, source="<pio>"):
    """Return one Result per .program. configs is keyed by program name.

    host maps filenames to C/C++ text, without includes or filesystem access.
    assign_pins opts into substitution of otherwise unknown pin numbers.
    """
    scope, programs = read_programs(text)
    if configs is None:
        configs = {}
    if not isinstance(configs, dict) or set(configs) - {p.name for p in programs}:
        raise ValueError("sidecar must be an object keyed by known program names")
    blocks = [(p.name, *b) for p in [scope] + programs for b in p.blocks]
    blocks = host_reader.Index(blocks, host or {}, source, programs)
    shared = _shared_flags(programs, configs)
    return [
        _lower(p, blocks, configs.get(p.name, {}), peers, force, scope.meta["publicSymbols"], assign_pins)
        for p, peers in zip(programs, shared)
    ]


def _host_text(path):
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError(f"Expected a regular host file up to 2 MB: {path}")
    return path.read_text(errors="replace")


def convert_file(path, config_path=None, *, force=False, host=None, assign_pins=False):
    path = Path(path)
    if config_path is None:
        adjacent = path.parent / "config" / (path.stem + ".json")
        if adjacent.is_file():
            config_path = adjacent
    configs = json.loads(Path(config_path).read_text()) if config_path else None
    text = path.read_text()
    if host and not isinstance(host, dict):
        programs = read_programs(text)[1]
        files = {}
        for location in [host] if isinstance(host, (str, Path)) else host:
            item = Path(location)
            if item.is_dir():
                for child in sorted(item.rglob("*")):
                    if (
                        not child.is_symlink()
                        and child.is_file()
                        and child.suffix.lower()
                        in (
                            ".c",
                            ".cc",
                            ".cpp",
                            ".cxx",
                            ".h",
                            ".hh",
                            ".hpp",
                            ".hxx",
                            ".ino",
                        )
                    ):
                        data = _host_text(child)
                        if any(p.name in data for p in programs):
                            files[str(child)] = data
            else:
                files[str(item)] = _host_text(item)
        host = files
    results = convert(text, configs, force=force, host=host, assign_pins=assign_pins, source=str(path))
    for result in results:
        result.report.update(source=str(path), sidecar=str(config_path) if config_path else None)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--summary", action="store_true", help="print one row per program")
    parser.add_argument(
        "--force", action="store_true", help="also emit marked unverified images when encodable"
    )
    parser.add_argument("--host", action="append", type=Path, help="C/C++ file or directory (repeatable)")
    parser.add_argument("--assign-pins", action="store_true", help="assign unbound pin-only parameters")
    parser.add_argument("--config", type=Path, help="explicit JSON sidecar for one input")
    parser.add_argument("-o", "--output", type=Path, help="write files under DIR/<source-stem>/")
    args = parser.parse_args()
    if args.config and len(args.files) != 1:
        parser.error("--config requires one input")
    if args.output and len({f.stem for f in args.files}) != len(args.files):
        parser.error("duplicate source stems would overwrite output")
    reports = []
    failed = False
    for path in args.files:
        try:
            for result in convert_file(
                path, args.config, force=args.force, host=args.host, assign_pins=args.assign_pins
            ):
                if args.output:
                    result.write(args.output / path.stem)
                r = result.report
                if args.summary:
                    reason = main_reason(r)
                    conditions = dict.fromkeys(item["code"] for item in r["conditions"])
                    if conditions:
                        reason += f" [if {', '.join(conditions)}]"
                    print(f"{result.name:<34} {result.verdict:<12} {reason}")
                reports.append(r)
        except (OSError, ValueError) as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            failed = True
    if not args.summary:
        print(json.dumps(reports, indent=2))
    return int(failed)


def main_reason(report):
    priority = (
        "side_width",
        "status",
        "exec_data",
        "cross_sm",
        "input_width",
        "osr_overwrite",
        "osr_observer",
        "sync",
        "sdk",
        "fifo_join",
        "missing",
    )
    reasons = [r for r in report["reasons"] if r["severity"] == report["verdict"]]
    if reasons:
        return min(
            reasons, key=lambda r: priority.index(r["code"]) if r["code"] in priority else len(priority)
        )["message"]
    return "One-to-one" + (" (rate missing)" if report["missing"] else "")


if __name__ == "__main__":
    raise SystemExit(main())
