"""PIO v0 source reader. Keep source locations separate from the pioasm JSON view."""

from dataclasses import dataclass, field
import operator
import re
import struct

# PIO assembler precedence, low to high. Bitwise operators bind *above* multiply.
OPS = {
    "<<": (1, operator.lshift),
    ">>": (1, operator.rshift),
    "+": (2, operator.add),
    "-": (2, operator.sub),
    "*": (3, operator.mul),
    "/": (3, lambda a, b: int(a / b)),
    "&": (4, operator.and_),
    "|": (4, operator.or_),
    "^": (4, operator.xor),
}
NAME = r"[A-Za-z_][A-Za-z_0-9]*"
NUMBER = r"(?:0[xX][a-fA-F0-9]+|0[bB][01]+|[0-9]+)"
TOKEN = re.compile(rf"(?i)\.word|{NUMBER}|{NAME}|::|<<|>>|!=|--|\S")
CONDS = ("", "!x", "x--", "!y", "y--", "x!=y", "pin", "!osre")
SRC = ("pins", "x", "y", "null", None, "status", "isr", "osr")
OUT = ("pins", "x", "y", "null", "pindirs", "pc", "isr", "exec")
MOV = ("pins", "x", "y", None, "exec", "pc", "isr", "osr")
SET = ("pins", "x", "y", None, "pindirs")
WAIT = ("gpio", "pin", "irq")


def bounded(value, lo=0, hi=31):
    if not lo <= value <= hi:
        raise ValueError(f"{value} is outside {lo}..{hi}")
    return value


def signed(n):
    return ((n + 0x80000000) & 0xFFFFFFFF) - 0x80000000


class Tokens:
    def __init__(self, text, lookup):
        self.tokens = TOKEN.findall(text.replace("−−", "--"))[::-1]
        self.lookup = lookup

    @property
    def next(self):
        return self.tokens[-1].lower() if self.tokens else ""

    def pop(self):
        if not self.tokens:
            raise ValueError("missing operand")
        return self.tokens.pop()

    def accept(self, *choices):
        if self.next in choices:
            return self.pop().lower()
        return ""

    def require(self, token):
        if not self.accept(token):
            raise ValueError(f"expected {token}")

    def end(self):
        if self.tokens:
            raise ValueError(f"unexpected {self.pop()}")

    def expr(self, minimum=0):
        token = self.pop()
        if token == "(":
            n = self.expr()
            self.require(")")
        elif token == "-":
            n = signed(-self.expr(3))
        elif token == "::":
            n = signed(int(f"{self.expr() & 0xFFFFFFFF:032b}"[::-1], 2))
        elif token.lower() in ("one", "zero"):
            n = int(token.lower() == "one")
        elif re.fullmatch(NUMBER, token):
            n = bounded(int(token, 0 if token[:2].lower() in ("0b", "0x") else 10), 0, 0x7FFFFFFF)
        else:
            n = self.lookup(token)
        while self.next in OPS and OPS[self.next][0] >= minimum:
            op = self.pop()
            rank, fn = OPS[op]
            b = self.expr(rank + 1)
            if op in ("<<", ">>"):
                bounded(b)
            n = signed(fn(n, b))
        return n

    def value(self, lo=0, hi=31):
        self.accept(",")
        return bounded(self.expr(), lo, hi)


@dataclass(frozen=True)
class Instruction:
    op: int
    arg: int
    delay: int = 0
    side: int | None = None

    @property
    def sel(self):
        return self.arg >> 5

    @property
    def idx(self):
        return self.arg & 31

    @property
    def exec(self):
        return (self.op, self.sel) in ((3, 7), (5, 4))

    @property
    def pc_write(self):
        return self.op in (3, 5) and self.sel == 5

    @property
    def irq(self):
        return self.op == 6 or self.op == 1 and self.sel & 3 == 2

    def legal(self):
        a, s = self.arg, self.sel
        if self.op == 1:
            return s & 3 < 2 or (s & 3 == 2 and not a & 8)
        if self.op == 2:
            return s not in (4, 5)
        if self.op == 4:
            return self.idx == 0
        if self.op == 5:
            return s != 3 and a & 24 != 24 and a & 7 != 4
        if self.op == 6:
            return not (a & 0x88)
        return self.op != 7 or s in (0, 1, 2, 4)

    def text(self, *, dioscuri=False, target=None):
        if not self.legal():
            return "reserved"
        a, s, n = self.arg, self.sel, self.idx
        relative = " rel" if self.irq and n & 16 else ""
        if self.op == 0:
            cond = "x != y" if s == 5 and not dioscuri else CONDS[s]
            base = "jmp    " + (cond + ", " if s else "") + str(n if target is None else target)
        elif self.op == 1:
            base = f"wait   {a >> 7} {WAIT[s & 3]}, {n & 7 if self.irq else n}{relative}"
        elif self.op in (2, 3):
            base = ("in     " + SRC[s] if self.op == 2 else "out    " + OUT[s]) + f", {n or 32}"
        elif self.op == 4:
            base, cond = ("pull   ", "ifempty ") if a & 128 else ("push   ", "iffull ")
            base += (cond if a & 64 else "") + ("block" if a & 32 else "noblock")
        elif self.op == 5:
            sign = ("", "~", "::")[(a >> 3) & 3]
            base = "nop" if a == 0x42 else f"mov    {MOV[s]}, {sign}{SRC[a & 7]}"
        elif self.op == 6:
            mode = ("set" if dioscuri else "nowait", "wait", "clear", "clear")[s]
            base = f"irq    {mode} {a & 7}{relative}"
        else:
            base = f"set    {SET[s]}, {n}"
        if self.side is not None:
            base = f"{base:<23}side {self.side}"
        if self.delay:
            base = f"{base:<30}[{self.delay}]"
        return base


def decode(word, sideset=None):
    bounded(word, 0, 65535)
    timing = word >> 8 & 31
    side = None
    if sideset:
        bits = sideset["size"]
        shift = 5 - bits
        if not sideset["optional"] or timing & 16:
            side = timing >> shift & ((1 << (bits - sideset["optional"])) - 1)
        timing &= (1 << shift) - 1
    return Instruction(word >> 13, word & 255, timing, side)


def instruction(t, meta):
    name = t.pop().lower()
    if name == "nop":
        op, arg = 5, 0x42
    elif name == "jmp":
        cond = ""
        if t.accept("!", "~"):
            cond = "!" + t.pop().lower()
        elif t.next in ("x", "y"):
            cond = t.pop().lower()
            if t.accept("!="):
                t.require("y")
                cond += "!=y"
            else:
                t.require("--")
                cond += "--"
        elif t.accept("pin"):
            cond = "pin"
        op, arg = 0, CONDS.index(cond) * 32 + t.value()
    elif name == "wait":
        pol = 1 if t.next in WAIT else t.value(0, 1)
        src = WAIT.index(t.pop().lower())
        idx = t.value(0, 7 if src == 2 else 31)
        if src == 0:
            meta["usedGPIORanges"] |= 1 << (idx >> 4)
        if src == 2 and t.accept("rel"):
            idx |= 16
        op, arg = 1, pol * 128 + src * 32 + idx
    elif name in ("in", "out", "set"):
        op, table = {"in": (2, SRC), "out": (3, OUT), "set": (7, SET)}[name]
        sel = table.index(t.pop().lower())
        arg = sel * 32 + (t.value() if op == 7 else t.value(1, 32) % 32)
    elif name in ("push", "pull"):
        pull = name == "pull"
        cond = t.accept("ifempty" if pull else "iffull")
        op, arg = 4, 128 * pull + 64 * bool(cond) + 32 * (t.accept("block", "noblock") != "noblock")
    elif name == "mov":
        dest = MOV.index(t.pop().lower())
        t.accept(",")
        transform = {"": 0, "~": 8, "!": 8, "::": 16}[t.accept("~", "!", "::")]
        op, arg = 5, dest * 32 + transform + SRC.index(t.pop().lower())
    elif name == "irq":
        mode = t.accept("set", "nowait", "clear", "wait")
        op, arg = 6, {"clear": 64, "wait": 32}.get(mode, 0) + t.value(0, 7)
        if t.accept("rel"):
            arg |= 16
    elif name == ".word":
        word = t.value(0, 65535)
        t.end()
        return word
    else:
        raise ValueError(f"unknown instruction {name}")
    ss = meta["sideset"]
    shift = 5 - (ss["size"] if ss else 0)
    delay = side = None
    while t.tokens:
        if delay is None and t.accept("["):
            delay = t.value(0, (1 << shift) - 1)
            t.require("]")
        elif side is None and ss and t.accept("side", "sideset", "side_set"):
            side = t.value(0, (1 << (ss["size"] - ss["optional"])) - 1)
        else:
            t.end()
    timing = delay or 0
    if side is not None:
        timing |= (side << shift) | (16 if ss["optional"] else 0)
    elif ss and not ss["optional"]:
        raise ValueError("missing mandatory side-set")
    return op << 13 | timing << 8 | arg


@dataclass
class Program:
    name: str
    line: int
    meta: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)
    labels: dict = field(default_factory=dict)
    locations: dict = field(default_factory=dict)
    blocks: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    address_data: set = field(default_factory=set)

    @property
    def words(self):
        return [int(i["hex"], 16) for i in self.meta["instructions"]]


def statements(text):
    """Strip comments outside quoted strings and preserve embedded code verbatim."""
    comment = block = None
    start, body = 0, []
    for num, raw in enumerate(text.splitlines(), 1):
        if block:
            if raw.strip() == "%}":
                yield start, "", dict(lang=block, contents="".join(body))
                block = None
            else:
                body.append(raw + "\n")
            continue
        clean = ""
        while raw:
            if comment:
                _, end, raw = raw.partition("*/")
                if end:
                    comment = None
                continue
            m = re.search(r'"[^"]*"|;|//|/\*', raw)
            if not m:
                clean += raw
                break
            clean += raw[: m.start()]
            raw = raw[m.end() :]
            if m[0] == "/*":
                comment = num
                clean += " "
            elif m[0].startswith('"'):
                clean += m[0]
            else:
                break
        clean = clean.strip()
        m = re.fullmatch(r"%\s*([\w-]*)\s*\{", clean)
        if m:
            start, block, body = num, m[1] or "c-sdk", []
        elif clean:
            yield num, clean, None
    if block or comment:
        raise ValueError(f"line {start if block else comment}: unterminated block")


def directive(name, rest, meta, lookup):
    t = Tokens(rest, lookup)
    if name == ".origin":
        meta["origin"] = t.value()
    elif name == ".side_set":
        count = t.value(1, 5)
        opt = bool(t.accept("opt", "optional"))
        meta["sideset"] = dict(
            size=bounded(count + opt, 1, 5), optional=opt, pindirs=bool(t.accept("pindirs"))
        )
    elif name in (".in", ".out"):
        pins = t.value(0, 32)
        if name == ".in" and pins != 32:
            raise ValueError("RP2350 input masking requires PIO v1")
        right = t.accept("right", "left") != "left"
        auto = t.accept("auto", "manual") == "auto"
        data = dict(pinCount=pins, right=right, threshold=t.value(1, 32) if t.tokens else 32)
        data["autopush" if name == ".in" else "autopull"] = auto
        meta[name[1:]] = data
    elif name == ".set":
        meta["setCount"] = t.value(0, 5)
    elif name == ".mov_status":
        fifo = {"txfifo": "TX", "rxfifo": "RX"}[t.pop().lower()]
        t.require("<")
        meta["movStatus"] = dict(type=f"STATUS_{fifo}_LESSTHAN", n=t.value())
    elif name == ".fifo":
        meta["fifoConfig"] = {"txrx": None, "tx": "PIO_FIFO_JOIN_TX", "rx": "PIO_FIFO_JOIN_RX"}[
            t.pop().lower()
        ]
    elif name == ".clock_div":
        div = struct.unpack("f", struct.pack("f", float(rest)))[0]
        if not 1 <= div < 65536:
            raise ValueError("invalid clock divider")
        if int(div * 256) != 256:
            meta["clockDiv"] = dict(int=int(div), frac=int(div * 256) % 256)
        return
    elif name == ".lang_opt":
        m = re.fullmatch(r'(\S+)\s+([^\s=]+)\s*=\s*("[^"]*"|\S+)', rest)
        if not m:
            raise ValueError("invalid language option")
        value = str(Tokens(m[3], lookup).expr()) if re.fullmatch(NUMBER, m[3]) else m[3]
        meta["langOpts"].append(dict(lang=m[1], name=m[2], value=value))
        return
    else:
        raise ValueError(f"unknown directive {name}")
    t.end()


def _compile(p, rows, globals_, default_version):
    meta = p.meta
    meta.update(
        name=p.name,
        pioVersion=default_version,
        origin=-1,
        wrapTarget=0,
        usedGPIORanges=0,
        publicSymbols={},
        publicLabels={},
        sideset=None,
        out=None,
        setCount=None,
        movStatus=None,
        fifoConfig=None,
        clockDiv=None,
        instructions=[],
        codeBlocks=[],
        langOpts=[],
    )
    meta["in"] = None
    values, definitions, public = dict(globals_), {}, set()
    ops, directives = [], []
    for line, src, block in rows:
        if block:
            p.blocks.append((line, block.copy()))
            block["contents"] = "".join(x for x in block["contents"].splitlines(True) if x.strip())
            meta["codeBlocks"].append(block)
            continue
        m = re.match(rf"(?i)(?:\.define\s+)?(public\s+|\*\s*)?({NAME})\s*(.*)", src)
        define = bool(re.match(r"(?i)\.define\s", src))
        if m and (define or m[3].startswith(":") and not m[3].startswith("::")):
            name = m[2]
            if name in definitions or name in values:
                p.errors.append((line, f"duplicate symbol {name}"))
                continue
            if m[1]:
                public.add(name)
            if define:
                definitions[name] = (line, m[3])
                continue
            values[name] = p.labels[name] = len(ops)
            src = m[3][1:].strip()
            if not src:
                continue
        parts = src.split(None, 1)
        key = parts[0].lower()
        rest = parts[1] if len(parts) == 2 else ""
        if re.search(
            r"(?i)\bjmppin\b|\.fifo\s+(txput|txget|rxget|putget)\b|irq\s+(prev|next)\b"
            r"|rxfifo\s*\[|mov\s+pindirs|\.mov_status\s+irq",
            src,
        ):
            p.errors.append((line, "RP2350 feature requires PIO v1"))
            continue
        if key.startswith(".") and key != ".word":
            if key in p.locations and key != ".lang_opt":
                p.errors.append((line, f"duplicate {key}"))
                continue
            p.locations[key] = line
            if key == ".pio_version":
                version = {"rp2040": 0, "rp2350": 1, "0": 0, "1": 1}.get(rest.lower())
                if version is None:
                    p.errors.append((line, f"unsupported PIO version {rest}"))
                else:
                    meta["pioVersion"] = version
            elif key in (".wrap_target", ".wrap"):
                if rest:
                    p.errors.append((line, f"unexpected operand after {key}"))
                meta["wrapTarget" if key == ".wrap_target" else "wrap"] = len(ops) - (key == ".wrap")
            else:
                directives.append((line, key, rest))
        else:
            ops.append((line, src))
    meta.setdefault("wrap", len(ops) - 1)
    active = set()

    def lookup(symbol):
        if symbol in p.labels:
            p.address_data.add(current)
        if symbol not in values:
            if symbol in active or symbol not in definitions:
                raise ValueError(f"undefined or cyclic symbol {symbol}")
            active.add(symbol)
            t = Tokens(definitions[symbol][1], lookup)
            values[symbol] = t.expr()
            t.end()
            active.remove(symbol)
        return values[symbol]

    current = p.line
    try:
        for name, (current, _) in definitions.items():
            lookup(name)
        for name in sorted(public):
            meta["publicLabels" if name in p.labels else "publicSymbols"][name] = values[name]
        for current, key, rest in directives:
            directive(key, rest, meta, lookup)
    except (ValueError, KeyError, ArithmeticError, RecursionError) as e:
        p.errors.append((current, str(e)))
        return values
    for current, src in ops:
        try:
            word = instruction(Tokens(src, lookup), meta)
            if src.split()[0].lower() == "jmp":
                p.address_data.discard(current)
            ins = decode(word, meta["sideset"])
            meta["instructions"].append(dict(hex=f"{word:04X}", instruction=ins.text()))
            p.lines.append(current)
        except (ValueError, KeyError, ArithmeticError, RecursionError) as e:
            p.errors.append((current, str(e)))
    for key in ("codeBlocks", "langOpts"):
        meta[key].sort(key=lambda b: b["lang"])
    return values


def read_programs(text):
    groups = [(Program("", 1), [])]
    names = set()
    for row in statements(text):
        m = re.fullmatch(rf"(?i)\.program\s+({NAME})", row[1])
        if m:
            if m[1] in names:
                raise ValueError(f"line {row[0]}: duplicate program {m[1]}")
            groups.append((Program(m[1], row[0]), []))
            names.add(m[1])
        else:
            groups[-1][1].append(row)
    global_p, rows = groups[0]
    values = _compile(global_p, rows, {}, 0)
    if global_p.errors or global_p.lines or set(global_p.locations) - {".pio_version"}:
        raise ValueError(f"invalid global scope {global_p.errors}")
    programs = []
    for p, rows in groups[1:]:
        try:
            _compile(p, rows, values, global_p.meta["pioVersion"])
        except (KeyError, ValueError) as exc:
            p.errors.append((p.line, str(exc)))
        programs.append(p)
    if not programs:
        raise ValueError("no .program found")
    return global_p, programs


def parse(text):
    """Return the official-style JSON data, raising on unsupported syntax."""
    scope, programs = read_programs(text)
    for p in programs:
        if p.errors or p.meta["pioVersion"]:
            raise ValueError(f"{p.name}: {p.errors or 'RP2350 program'}")
    return dict(
        pioASMVersion="2.2", publicSymbols=scope.meta["publicSymbols"], programs=[p.meta for p in programs]
    )
