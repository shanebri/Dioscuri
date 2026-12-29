"""Restricted integer expressions in Pico SDK initializers. No C execution."""

import re
import operator
import struct

TOKEN = re.compile(
    r"(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?[fF]?|0[xX][\da-fA-F]+[uUlL]*|0[bB][01]+[uUlL]*|\d+[uUlL]*|[A-Za-z_]\w*|\+\+|--|<<|>>|&&|\|\||==|!=|<=|>=|\S"
)
PRECEDENCE = {
    op: n
    for n, group in enumerate(("||", "&&", "|", "^", "&", "== !=", "< > <= >=", "<< >>", "+ -", "* / %"), 1)
    for op in group.split()
}
BINARY = dict(
    zip(
        "+ - * & | ^ << >> == != < <= > >=".split(),
        (
            operator.add,
            operator.sub,
            operator.mul,
            operator.and_,
            operator.or_,
            operator.xor,
            operator.lshift,
            operator.rshift,
            operator.eq,
            operator.ne,
            operator.lt,
            operator.le,
            operator.gt,
            operator.ge,
        ),
    )
)
TYPES = {"uint": (32, True), "int": (32, False), "unsigned": (32, True), "bool": (1, True)}
for width in (8, 16, 32, 64):
    for prefix in ("", "u"):
        TYPES[f"{prefix}int{width}_t"] = (width, bool(prefix))

CONSTANTS = dict(
    true=1,
    false=0,
    GPIO_OVERRIDE_NORMAL=0,
    GPIO_OVERRIDE_INVERT=1,
    pio_pins=0,
    pio_x=1,
    pio_y=2,
    pio_null=3,
    pio_pindirs=4,
    pio_pc=5,
    pio_isr=6,
    pio_osr=7,
)


class Macro(str):
    """Object-like macro. Expand tokens before applying operator precedence."""


class Unknown(ValueError):
    def __init__(self, *names):
        self.names = set(names)
        super().__init__(", ".join(names))


def single(value):
    return struct.unpack("f", struct.pack("f", float(value)))[0]


class Number(int):
    """Keep C unsigned wrap and the width of long long mask expressions."""

    def __new__(cls, value, width=32, unsigned=False):
        if unsigned:
            value &= (1 << width) - 1
        elif not -(1 << (width - 1)) <= value < 1 << (width - 1):
            raise ValueError("signed overflow")
        v = super().__new__(cls, value)
        v.width, v.unsigned = max(32, width), unsigned and width >= 32
        return v


def _encode(name, args):
    def checked(value, lo, hi):
        if not lo <= value <= hi:
            raise ValueError("invalid SDK encoder operand")
        return value

    match name, args:
        case "pio_encode_push", [conditional, block]:
            return 0x8000 | bool(conditional) << 6 | bool(block) << 5
        case "pio_encode_nop", []:
            return 0xA042
        case "pio_encode_in", [src, n]:
            return 0x4000 | checked(src, 0, 7) << 5 | (checked(n, 1, 32) & 31)
        case "pio_encode_set", [dest, n] if dest in (0, 1, 2, 4):
            return 0xE000 | dest << 5 | checked(n, 0, 31)
        case (("pio_encode_mov" | "pio_encode_mov_not" | "pio_encode_mov_reverse"), [dest, src]):
            return (
                0xA000
                | checked(dest, 0, 7) << 5
                | checked(src, 0, 7)
                | {"pio_encode_mov": 0, "pio_encode_mov_not": 8, "pio_encode_mov_reverse": 16}[name]
            )
        case "pio_encode_out", [dest, n]:
            return 0x6000 | checked(dest, 0, 7) << 5 | (checked(n, 1, 32) & 31)
        case "pio_encode_pull", [conditional, block]:
            return 0x8080 | bool(conditional) << 6 | bool(block) << 5
        case (("pio_encode_wait_gpio" | "pio_encode_wait_pin"), [high, n]):
            return 0x2000 | bool(high) << 7 | (name == "pio_encode_wait_pin") << 5 | checked(n, 0, 31)
        case "pio_encode_jmp", [address]:
            return checked(address, 0, 31)
        case "pio_encode_delay", [delay]:
            return checked(delay, 0, 31) << 8
        case (("pio_encode_sideset" | "pio_encode_sideset_opt"), [width, value]):
            opt = name.endswith("_opt")
            checked(width, 1, 5 - opt)
            return (opt << 12) | checked(value, 0, (1 << width) - 1) << (13 - width - opt)
    raise ValueError("unknown SDK encoder")


class Expression:
    def __init__(self, text):
        if len(text) > 4096:
            raise ValueError("expression too long")
        self.tokens = TOKEN.findall(text) + [""]
        self.at = 0

    def take(self, token):
        if self.tokens[self.at] == token:
            self.at += 1
            return True
        return False

    def expect(self, token):
        if not self.take(token):
            raise ValueError("unexpected token")

    def parse(self, minimum=0):
        token = self.tokens[self.at]
        self.at += 1
        if token == "(":
            cast = self.tokens[self.at]
            if cast == "unsigned" and self.tokens[self.at + 1] == "int":
                self.at += 1
            if (cast in TYPES or cast == "float") and self.tokens[self.at + 1] == ")":
                self.at += 2
                node = ("cast", cast, self.parse(11))
            else:
                node = self.parse()
                self.expect(")")
        elif token in ("+", "-", "!", "~"):
            node = ("unary", token, self.parse(11))
        elif "." in token:
            node = ("number", single(token.rstrip("fF")))
        elif token and token[0].isdigit():
            raw = token.lower().rstrip("ul")
            suffix = token[len(raw) :].lower()
            if suffix not in ("", "u", "l", "ll", "ul", "ull", "lu", "llu"):
                raise ValueError("invalid integer suffix")
            number = int(raw, 8 if re.fullmatch(r"0[0-7]+", raw) else 0)
            if number >= 1 << 64:
                raise ValueError("literal too large")
            base10 = not raw.startswith("0")
            width = (
                64
                if "ll" in suffix or number >= 1 << 32 or base10 and "u" not in suffix and number >= 1 << 31
                else 32
            )
            node = (
                "number",
                Number(number, width, "u" in suffix or not base10 and number >= 1 << (width - 1)),
            )
        elif re.fullmatch(r"[a-zA-Z_]\w*", token):
            if self.take("("):
                args = [] if self.tokens[self.at] == ")" else [self.parse()]
                while self.take(","):
                    args.append(self.parse())
                self.expect(")")
                node = ("call", token, args)
            else:
                node = ("name", token)
        else:
            raise ValueError("unsupported expression")
        while PRECEDENCE.get(self.tokens[self.at], 0) >= max(minimum, 1):
            op = self.tokens[self.at]
            self.at += 1
            node = ("binary", op, node, self.parse(PRECEDENCE[op] + 1))
        if minimum == 0 and self.take("?"):
            yes = self.parse()
            self.expect(":")
            node = ("if", node, yes, self.parse())
        return node


def _value(node, env):
    kind, *args = node
    if kind == "number":
        return args[0]
    if kind == "name":
        name = args[0]
        value = env.get(name, CONSTANTS.get(name))
        if isinstance(value, Unknown):
            raise value
        if value is None:
            raise Unknown(name)
        if isinstance(value, (Number, float)):
            return value
        return Number(value, 64 if value >= 1 << 32 else 32, value >= 1 << 31)
    if kind == "cast":
        v = _value(args[1], env)
        if args[0] == "float":
            return single(v)
        if args[0] == "bool":
            return Number(int(bool(v)))
        return Number(int(v), *TYPES[args[0]])
    if kind == "call":
        values = [_value(a, env) for a in args[1]]
        if args[0] in ("MIN", "MAX") and len(values) == 2:
            return (min if args[0] == "MIN" else max)(values)
        return Number(_encode(args[0], values))
    if kind == "if":
        return _value(args[1] if _value(args[0], env) else args[2], env)
    op = args[0]
    left = _value(args[1], env)
    if kind == "unary":
        if op == "!":
            return Number(int(not left))
        if isinstance(left, float) and op in ("+", "-"):
            return left if op == "+" else -left
        return Number({"+": int(left), "-": -left, "~": ~left}[op], left.width, left.unsigned)
    if op in ("&&", "||"):
        return Number(
            bool(left and _value(args[2], env)) if op == "&&" else bool(left or _value(args[2], env))
        )
    right = _value(args[2], env)
    if isinstance(left, float) or isinstance(right, float):
        a, b = single(left), single(right)
        result = a / b if op == "/" else BINARY[op](a, b)
        return Number(int(result)) if type(result) is bool else single(result)
    if op in ("<<", ">>"):
        if not 0 <= right < left.width or left < 0:
            raise ValueError("invalid shift")
        return Number(BINARY[op](left, right), left.width, left.unsigned)
    width = max(left.width, right.width)
    unsigned = left.unsigned and left.width == width or right.unsigned and right.width == width
    a, b = (Number(v, width, unsigned) for v in (left, right))
    if op in ("/", "%"):
        q = abs(a) // abs(b) * (-1 if (a < 0) != (b < 0) else 1)
        result = q if op == "/" else a - q * b
    else:
        result = BINARY[op](a, b)
    return Number(int(result)) if type(result) is bool else Number(result, width, unsigned)


def integer(text, env):
    # Bound both recursion and the total output of nested definitions.
    if len(text) > 4096:
        raise ValueError("expression too long")
    pending = TOKEN.findall(text)[::-1]
    expanded = []
    for _ in range(4096):
        if not pending:
            break
        token = pending.pop()
        macro = env.get(token)
        if isinstance(macro, Macro):
            if len(macro) > 4096:
                raise ValueError("macro too long")
            pending.extend(reversed(TOKEN.findall(macro)))
            if len(pending) > 4096:
                raise ValueError("macro expansion too long")
        else:
            expanded.append(token)
    else:
        raise ValueError("recursive or long macro")
    parser = Expression(" ".join(expanded))
    tree = parser.parse()
    parser.expect("")
    return _value(tree, env)


def arguments(text):
    args = []
    depth = begin = 0
    for n, ch in enumerate(text):
        depth += (ch == "(") - (ch == ")")
        if not depth and ch == ",":
            args.append(text[begin:n].strip())
            begin = n + 1
    if depth:
        raise ValueError("unbalanced SDK arguments")
    return args + [text[begin:].strip()]
