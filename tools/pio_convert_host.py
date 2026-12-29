"""Bounded C/C++ source indexing for the PIO setup reader.

System headers are never opened. Grouping delimiters before looking for
statements keeps a declaration, a call argument and a control body separate.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
import re


@dataclass(frozen=True)
class Location:
    file: str
    line: int

    def record(self, **values):
        return dict(file=self.file, line=self.line, **values)


class Token(str):
    def __new__(cls, text, loc, children=(), space=False):
        t = super().__new__(cls, text)
        t.loc, t.children, t.space = loc, children, space
        return t


PAIRS = {"(": ")", "[": "]", "{": "}"}
LEX = re.compile(
    r"""\s+|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|(?:u8|[uUL])?R"(?P<delim>[^\s\\()]{0,16})\("""
    r"""|(?:u8|[uUL])?(?:"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*')"""
    r"""|[0-9]\w*(?:'\w+)+|\w+|->|::|\+\+|--|<<=?|>>=?|&&|\|\||[+\-*/%&|^!=<>]=|."""
)
NAME = re.compile(r"[A-Za-z_]\w*")
CONTROL = {"if", "for", "while", "switch", "catch", "sizeof", "return", "else", "do"}
SDK_PREFIX = ("__", "_MSC", "PICO_", "PIO_", "RP2040", "RP2350", "ARDUINO", "LIB_", "CYW43_")


def spell(tokens):
    parts = []
    for t in tokens:
        if parts and t.space:
            parts.append(" ")
        parts.append(str(t))
        if t in PAIRS:
            parts.extend((spell(t.children), PAIRS[t]))
    return "".join(parts)


def split(tokens, separator=","):
    if not tokens:
        return []
    result = [[]]
    for t in tokens:
        if t == separator:
            result.append([])
        else:
            result[-1].append(t)
    return result


def flatten(tokens):
    for t in tokens:
        yield t
        if t.children:
            yield from flatten(t.children)


def lex(source, file, start):
    """Splice logical lines before recognizing any comments or literals.

    Keep the physical line of the first character of each token. Directives
    are gathered *after* lexing, so comments in a define cannot become code.
    """
    if len(source) > 2_000_000:
        raise ValueError("C input exceeds size bound")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    removed = []

    def splice(match):
        removed.append(match.start() - 2 * len(removed))
        return ""

    source = re.sub(r"\\\n", splice, source)
    line = start
    pos = 0
    space = False
    directive = None
    where = Location(file, start)
    while pos < len(source):
        m = LEX.match(source, pos)
        raw = m[0]
        loc = Location(file, line + bisect_right(removed, pos))
        if m["delim"] is not None:
            end = ")" + m["delim"] + '"'
            close = source.find(end, m.end())
            if close < 0:
                raise ValueError(f"Unterminated raw string at line {loc.line}")
            # C++ restores splices inside raw literals. A splice that
            # creates the closing delimiter can expose or hide later code.
            if bisect_right(removed, close + len(end) - 1) > bisect_right(removed, close):
                raise ValueError(f"Spliced raw string terminator at line {loc.line}")
            raw = source[pos : close + len(end)]
        elif raw in ("'", '"') or raw.startswith("/*") and not raw.endswith("*/"):
            raise ValueError(f"Unterminated literal or comment at line {loc.line}")
        pos += len(raw)
        if raw.isspace() or raw.startswith(("//", "/*")):
            if raw.startswith("//") and bisect_right(removed, pos) > bisect_right(removed, m.start()):
                if re.search(r"\b(?:pio_sm_|sm_config_set_|input_sync_bypass|instr_mem)", raw):
                    yield Token("#hidden_pio", loc)
            if "\n" in raw:
                if directive is not None and not raw.startswith("/*"):
                    yield Token("".join(directive), where)
                    directive = None
                line += raw.count("\n")
            space = True
            continue
        line += raw.count("\n")
        if '"' in raw or raw.endswith("'"):
            raw = "__literal"
        elif raw[0].isdigit():
            raw = raw.replace("'", "")
        if directive is not None:
            directive.append((" " if space else "") + raw)
        elif raw == "#":
            directive = ["#"]
            where = loc
        else:
            yield Token(raw, loc, space=space)
        space = False
    if directive is not None:
        yield Token("".join(directive), where)


def preprocess(tokens, defined, notes, directives):
    """Select known arms. Retain unknown preprocessor arms as guarded blocks."""
    active = True
    stack = []
    macros = {}
    for i, t in enumerate(tokens):
        if not t.startswith("#"):
            if active:
                yield t
            continue
        text = t[1:].strip()
        cmd, _, rest = text.replace("\t", " ").partition(" ")
        rest = rest.split("//")[0].strip()
        if cmd in ("else", "elif", "endif"):
            if not stack:
                raise ValueError("unpaired preprocessor directive")
            outer, taken, guards = stack.pop()
            if cmd == "endif":
                if guards:
                    yield from lex("}" * guards, t.loc.file, t.loc.line)
                active = outer
                continue
            active = outer and not taken
        else:
            outer, taken, guards = active, False, 0
        if cmd in ("if", "ifdef", "ifndef", "elif", "else"):
            if len(stack) > 48:
                raise ValueError("preprocessor nesting bound")
            test = rest if cmd in ("if", "elif") else "defined(" + rest + ")"
            m = re.fullmatch(r"(!?)\s*defined\s*(?:\(\s*)?(\w+)\s*\)?", test)
            known = True if cmd == "else" else None
            if test in macros and macros[test] in ("0", "1"):
                known = macros[test] == "1"
            if test in ("0", "1", "true", "false"):
                known = test in ("1", "true")
            if m:
                name = m[2]
                # A C linkage block has no setup effects. Keep its braces
                # together without deciding whether this is a C++ build.
                if name == "__cplusplus" and (
                    tokens[i + 1 : i + 4] == ["extern", "__literal", "{"] or tokens[i + 1 : i + 2] == ["}"]
                ):
                    known = True
                elif name in macros:
                    known = True
                elif cmd == "ifndef" and i == 0 and len(tokens) > 1 and macro(tokens[1])[0] == name:
                    known = False  # conventional include guard
                elif name not in defined and not name.startswith(SDK_PREFIX + ("NDEBUG",)):
                    known = False
                    if active:
                        notes.append(t.loc.record(message=f"{name} is not defined in the supplied input"))
                if known is not None and (bool(m[1]) ^ (cmd == "ifndef")):
                    known = not known
            if active and guards and known is not False:
                yield from lex("} else {", t.loc.file, t.loc.line)
            if active and known is None:
                yield from lex("if (__unknown_preprocessor) {", t.loc.file, t.loc.line)
                guards += 1
            active = active and known is not False
            stack.append((outer, taken or (known is True), guards))
        elif active and cmd == "hidden_pio":
            raise ValueError(f"Line {t.loc.line}: spliced line comment hides a PIO operation")
        elif active and cmd in ("define", "undef"):
            name = rest.split("(", 1)[0].split(" ", 1)[0]
            directives.append(t)
            if any(guard for _, _, guard in stack):
                # Neither conditional definitions nor their negations are facts.
                macros.pop(name, None)
                unknown = Token("#undef " + name, t.loc)
                directives.append(unknown)
                yield unknown
                continue
            if cmd == "define":
                macros[name] = macro(t)[1]
            else:
                macros.pop(name, None)
            yield t
    if stack:
        raise ValueError("unterminated preprocessor conditional")


def groups(tokens):
    current = []
    stack = []
    for t in tokens:
        if t in PAIRS:
            if len(stack) >= 48:
                raise ValueError("C nesting bound")
            stack.append((current, t))
            current = []
        elif t in (")", "]", "}"):
            if not stack or PAIRS[stack[-1][1]] != t:
                raise ValueError("unbalanced C delimiters")
            parent, op = stack.pop()
            parent.append(Token(op, op.loc, current, op.space))
            current = parent
        else:
            current.append(t)
    if stack:
        raise ValueError("unbalanced C delimiters")
    return current


def macro(t):
    m = re.match(r"#\s*(?:define|undef)\s+(\w+)(?:\s+(.+))?$", t)
    return (m[1], m[2]) if m else (None, None)


def statements(tokens):
    """Return (kind, expression, body, alternative) nodes, including single arms."""

    def one(pos, depth):
        if depth > 48:
            raise ValueError("C statement nesting bound")
        token = tokens[pos]
        if token == "do":
            item, end = one(pos + 1, depth + 1)
            if tokens[end : end + 2] != ["while", "("]:
                raise ValueError("Malformed do loop")
            test = tokens[end + 1].children
            return ("do", test, [item], []), end + 2
        if token == "{":
            return ("block", [], statements(token.children), []), pos + 1
        if token.startswith("#"):
            return ("macro", [token], [], []), pos + 1
        if token in ("if", "for", "while", "switch") and pos + 1 < len(tokens) and tokens[pos + 1] == "(":
            expr = tokens[pos + 1].children
            body, end = one(pos + 2, depth + 1)
            alt = []
            if token == "if" and end < len(tokens) and tokens[end] == "else":
                other, end = one(end + 1, depth + 1)
                alt = [other]
            return (str(token), expr, [body], alt), end
        end = pos
        while end < len(tokens) and tokens[end] != ";":
            if tokens[end] == "{" and "=" not in tokens[pos:end]:
                return ("unsupported", tokens[pos:end], statements(tokens[end].children), []), end + 1
            end += 1
        return ("simple", tokens[pos:end], [], []), end + 1

    nodes = []
    pos = 0
    while pos < len(tokens):
        node, pos = one(pos, 0)
        nodes.append(node)
    return nodes


@dataclass(eq=False)
class Function:
    name: str
    loc: Location
    args: list
    body: list
    owner: str
    defines: dict
    notes: list
    calls: list = field(default_factory=list)
    names: set = field(default_factory=set)
    setup: bool = False
    required: int = 0
    template: bool = False
    jumps: list = field(default_factory=list)


def sdk_effect(name):
    return name.startswith(
        (
            "pio_sm_exec",
            "pio_sm_set_",
            "sm_config_set_",
            "pio_set_input_sync_bypass",
            "gpio_set_outover",
            "gpio_set_inover",
            "gpio_set_oeover",
        )
    ) or name in ("pio_sm_init", "pio_sm_put", "pio_sm_put_blocking", "pio_sm_restart", "pio_sm_clear_fifos")


def labels(tokens):
    """Labels are statement prefixes. A colon in a ternary or :: isn't one."""
    for i, t in enumerate(tokens):
        if t == "goto" or (
            i + 1 < len(tokens)
            and tokens[i + 1] == ":"
            and NAME.fullmatch(t)
            and (not i or tokens[i - 1] in (";", "}", "{", "(", "else", ":"))
            and t != "default"
        ):
            yield t
        if t == "{":
            yield from labels(t.children)


def calls(tokens):
    for i, t in enumerate(tokens):
        if t == "(" and i and NAME.fullmatch(tokens[i - 1]) and tokens[i - 1] not in CONTROL:
            yield tokens[i - 1], split(t.children)
        if t.children:
            yield from calls(t.children)


def signature(head, defines):
    if not head or head[0] in CONTROL:
        return None
    if head[-1] in defines and defines[head[-1]] and defines[head[-1]].startswith("("):
        head = head[:-1] + groups(lex(defines[head[-1]], head[-1].loc.file, head[-1].loc.line))
    if ":" in head:
        boundary = head.index(":")
        if head[boundary - 1] in ("public", "private", "protected"):
            return signature(head[boundary + 1 :], defines)
        tail = head[boundary + 1 :]
        head = head[:boundary]
    else:
        tail = []
    candidates = [i for i, t in enumerate(head) if t == "(" and i]
    if not candidates or "=" in head:
        return None
    i = candidates[-1]
    name = head[i - 1]
    if name == "(" and len(name.children) == 1:
        name = name.children[0]
    if not NAME.fullmatch(name) or name in CONTROL:
        return None
    args = split(head[i].children)
    if args == [["void"]]:
        args = []
    return name, args, tail


class Index:
    def __init__(self, blocks, host, source, programs):
        self.functions = []
        self.size = 0
        self.globals = []
        self.source = source
        self.host = bool(host)
        self.programs = {p.name for p in programs}
        self.labels = {
            p.name: {p.name + "_offset_" + label for label in p.meta["publicLabels"]} for p in programs
        }
        self.errors = []
        self.defines = {}
        self.global_names = set()
        self.macro_files = {}
        inputs = [
            (source, line + 1, b["contents"], owner) for owner, line, b in blocks if b["lang"] == "c-sdk"
        ]
        inputs.extend((str(path), 1, text, None) for path, text in sorted(host.items()))
        if sum(len(x[2]) for x in inputs) > 4_000_000:
            raise ValueError("combined host size bound")
        defined = set()
        units = []
        for file, line, text, owner in inputs:
            try:
                tokens = list(lex(text, file, line))
            except ValueError as exc:
                self.errors.append(f"{file}: {exc}")
                continue
            self.size += len(tokens)
            if len(tokens) > 150000 or self.size > 300000:
                raise ValueError("C token bound")
            for t in tokens:
                if t.startswith("#"):
                    m = re.match(r"#\s*define\s+(\w+)", t)
                    if m:
                        defined.add(m[1])
            units.append((file, tokens, owner))
        macros = {}
        self.noops = set()
        invalid = set()
        outside = []
        for file, tokens, owner in units:
            notes = []
            try:
                directives = []
                body = groups(preprocess(tokens, defined, notes, directives))
                first = len(self.functions)
                self.scan(body, owner, {}, notes)
                # Recover effects in global initializers and unsupported syntax
                # which the function finder did not assign to a body.
                indexed = {id(n) for f in self.functions[first:] for n, _ in f.calls}
                outside.extend(n for n in flatten(body) if id(n) not in indexed and sdk_effect(n))
                outside.extend(n for n, _ in calls(body) if id(n) not in indexed and not sdk_effect(n))
                for t in directives:
                    undef = re.match(r"#\s*undef\s+(\w+)", t)
                    if undef:
                        invalid.add(undef[1])
                    m = re.match(r"#\s*define\s+(\w+)(.*)", t)
                    if m:
                        if re.fullmatch(r"\([^()]*\)\s*\(\(void\)0\)", m[2]):
                            self.noops.add(m[1])
                        else:
                            invalid.add(m[1])
                        macros.setdefault(m[1], set()).update(re.findall(r"\w+|##", m[2]))
            except (ValueError, IndexError, RecursionError) as exc:
                self.errors.append(f"{file}: {exc}")
        self.lookup = {}
        self.by_name = {}
        for f in self.functions:
            self.by_name.setdefault(f.name, []).append(f)
            for arity in range(f.required, len(f.args) + 1):
                self.lookup.setdefault((f.name, arity), []).append(f)
            f.setup = "pio_sm_init" in f.names
        # A call hidden inside another expression cannot be assumed pure.
        # Propagate through helpers and macro aliases, without expanding them.
        self.effects = set()
        reverse = {}
        for key, refs in [(f.name, f.names) for f in self.functions] + list(macros.items()):
            for name in refs:
                reverse.setdefault(name, set()).add(key)
                if sdk_effect(name) or name in (
                    "execctrl",
                    "pinctrl",
                    "shiftctrl",
                    "clkdiv",
                    "instr",
                    "instr_mem",
                    "input_sync_bypass",
                    "##",
                    "goto",
                ):
                    self.effects.add(key)
        pending = list(self.effects)
        while pending:
            for n in reverse.get(pending.pop(), ()):
                if n not in self.effects:
                    self.effects.add(n)
                    pending.append(n)
        self.macros = self.effects & macros.keys()
        self.macros.update(n for n in macros if sdk_effect(n) or n.endswith("_program_get_default_config"))
        self.noops.difference_update(invalid | self.by_name.keys() | self.macros)
        for n in outside:
            if sdk_effect(n) or n in self.macros:
                self.errors.append(f"{n.loc.file}:{n.loc.line}: Unindexed PIO operation {n}")
        for _ in range(6):
            for f in self.functions:
                if any(g.setup for call, args in f.calls for g in self.lookup.get((call, len(args)), ())):
                    f.setup = True

    def external_callers(self, used, callbacks):
        pending = [f for f in self.functions if f not in used and not f.setup]
        pending.extend(f for name in callbacks for f in self.by_name.get(name, ()))
        names = set(callbacks)
        while pending:
            f = pending.pop()
            for name, _ in f.calls:
                if name not in names:
                    names.add(name)
                    pending.extend(g for g in self.by_name.get(name, ()) if g in used)
        return names

    def reset_budget(self):
        self.remaining = 4_000_000

    def spend(self, n):
        self.remaining -= n
        if self.remaining < 0:
            raise ValueError("C evaluation work bound")

    def scan(self, tokens, owner, defines, notes):
        head = []
        loose = []
        for t in tokens:
            if t.startswith("#"):
                name, value = macro(t)
                if name:
                    defines[name] = value
                    if not t.loc.file.lower().endswith((".h", ".hpp", ".hh", ".hxx")):
                        continue
                    self.macro_files.setdefault(t.loc.file, set()).add(name)
                    if name not in self.defines:
                        self.defines[name] = value
                    elif self.defines[name] != value:
                        self.defines[name] = None
                continue
            if t == ";":
                if head:
                    if owner is not None:
                        loose.extend([*head, t])
                    if "pio_sm_config" in head and "=" not in head:
                        self.global_names.add(str(head[-1]))
                    if "=" in head and ("const" in head or "constexpr" in head or "pio_sm_config" in head):
                        self.globals.append(head)
                head = []
            elif t == "{" and "=" not in head:
                if (
                    ":" in head
                    and head[-1] not in ("(", "{")
                    and "(" in head
                    and head.index("(") < head.index(":")
                ):
                    head.append(t)
                    continue
                if head and head[0] == "enum":
                    # Enumerators are not executable comma expressions.
                    # Unknown constants stay unresolved when used.
                    head = []
                    continue
                sig = signature(head, defines)
                if sig:
                    name, args, tail = sig
                    init = []
                    for part in split(tail):
                        if len(part) == 2 and part[1] in ("(", "{"):
                            # Keep a base constructor's multi-argument
                            # expression grouped (not a comma statement).
                            val = part[1].children
                            if "," in val:
                                val = [Token("(", part[1].loc, val)]
                            init.extend([part[0], Token("=", t.loc), *val, Token(";", t.loc)])
                    self.add(name, args, init + list(t.children), owner, defines, notes, "template" in head)
                elif head and head[0] in ("extern", "namespace", "class", "struct", "template"):
                    self.scan(t.children, owner, defines.copy(), notes)
                elif head and "if" in head and "__unknown_preprocessor" in set(flatten(head)):
                    # A setup under an unknown file-scope guard is not unconditional.
                    if any(
                        k == "pio_sm_init" or k.endswith("_program_get_default_config")
                        for k in flatten(t.children)
                    ):
                        self.errors.append("Unknown file-scope setup guard")
                elif owner is not None:
                    loose.extend([*head, t])
                head = []
            else:
                head.append(t)
        if owner is not None and loose:
            self.add(Token("<fragment>", loose[0].loc), [], loose, owner, defines, notes)

    def add(self, name, args, tokens, owner, defines, notes, template=False):
        if len(self.functions) >= 1024 or len(defines) > 4096:
            raise ValueError("C function or macro bound")
        params = [a[: a.index("=")] if "=" in a else a for a in args]
        f = Function(str(name), name.loc, params, statements(tokens), owner, defines.copy(), notes)
        f.required = sum("=" not in a for a in args)
        f.template = template
        f.jumps = list(labels(tokens))
        f.calls = list(calls(tokens))
        f.names = {str(t) for t in flatten(tokens) if NAME.fullmatch(t)}
        self.functions.append(f)
