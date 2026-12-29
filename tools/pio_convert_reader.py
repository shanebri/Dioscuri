"""Conservative statement interpreter. Only SDK effects have a runtime model."""

from dataclasses import dataclass, field
import re

if __package__:
    from . import pio_convert_c as ce
    from .pio_convert_host import NAME, Location, macro, spell, split, flatten, calls, sdk_effect
else:
    import pio_convert_c as ce
    from pio_convert_host import NAME, Location, macro, spell, split, flatten, calls, sdk_effect

MASK = (1 << 30) - 1
PIN_KEYS = {"in_base", "out_base", "set_base", "side_base", "jmp_pin"}
# SDK namespaces are not a proof of harmlessness. In particular a driver
# may define its own dma_* or irq_* routine that reconfigures the SM.
HARMLESS = frozenset(
    """
    printf puts putchar assert static_assert tight_loop_contents
    clock_get_hz sleep_ms sleep_us sleep_until busy_wait_us busy_wait_ms busy_wait_us_32
    adc_init adc_gpio_init gpio_get gpio_pull_up gpio_pull_down gpio_set_pulls gpio_disable_pulls
    gpio_set_function pio_gpio_init pio_add_program pio_can_add_program
    pio_claim_unused_sm pio_sm_claim pio_sm_is_claimed pio_sm_clkdiv_restart
    pio_get_index pio_get_dreq pio_sm_get_enabled pio_sm_get_pc
    pio_interrupt_clear pio_interrupt_get pio_set_irq0_source_enabled
    pio_set_irq1_source_enabled pio_set_irqn_source_enabled pio_set_irq0_source_mask_enabled
    pio_set_irq1_source_mask_enabled pio_set_irqn_source_mask_enabled
    irq_set_enabled irq_set_priority irq_set_exclusive_handler irq_add_shared_handler
    irq_remove_handler irq_clear irq_set_pending irq_set_mask_enabled
    dma_claim_unused_channel dma_channel_claim dma_channel_unclaim dma_channel_abort
    dma_channel_get_default_config dma_channel_configure dma_channel_set_config
    dma_channel_set_irq0_enabled dma_channel_set_irq1_enabled dma_irqn_acknowledge_channel
    dma_irqn_set_channel_enabled dma_channel_set_read_addr dma_channel_set_write_addr
    dma_channel_set_trans_count dma_channel_set_transfer_count dma_channel_is_busy
    dma_channel_start dma_start_channel_mask dma_channel_acknowledge_irq0 dma_channel_acknowledge_irq1
    channel_config_set_bswap channel_config_set_chain_to channel_config_set_dreq
    channel_config_set_read_increment channel_config_set_ring channel_config_set_transfer_data_size
    channel_config_set_write_increment channel_config_set_high_priority channel_config_set_irq_quiet
    channel_config_set_enable channel_config_set_sniff_enable
""".split()
)


ERROR = (ValueError, ArithmeticError, TypeError, KeyError, RecursionError, IndexError)
Unknown = ce.Unknown


def norm(s):
    return re.sub(r"\s+", "", s).lstrip("&*")


def unresolved(value):
    return isinstance(value, Unknown)


def names(value):
    return value.names if unresolved(value) else set()


def identity(value):
    if unresolved(value):
        return tuple(sorted(value.names))
    return str(value)


MUTATIONS = {"++", "--", "+=", "-=", "|=", "&=", "^=", "*=", "/=", "%=", "<<=", ">>="}
REGISTERS = {"instr_mem", "execctrl", "shiftctrl", "pinctrl", "clkdiv", "instr", "addr"}


def writes_register(ts):
    """Scan once, including nested writes and address-taking. A pointer
    to an SM register can escape through an alias the reader cannot follow.
    Reads of TX/RX FIFOs indexed by a variable named sm are ordinary I/O.
    """
    fields = list(flatten(ts))
    address = ref = False
    for i, t in enumerate(fields):
        if t in (",", ";"):
            address = ref = False
        if t == "&" or t.startswith("hw_") or t in ("++", "--"):
            address = True
        if (
            i
            and fields[i - 1] in (".", "->")
            and (t in REGISTERS or t == "sm" and i + 1 < len(fields) and fields[i + 1] == "[")
        ):
            ref = True
            if address:
                return True
        if ref and (t in MUTATIONS or t == "="):
            return True
    return False


def possible_same(target, args):
    # Distinct formal names (or different spellings of a pointer) prove
    # nothing. Only compare literal identities from the two scopes.
    for i, (known, arg) in enumerate(zip(target, args)):
        key = norm(spell(arg))
        if i == 0 and known in (("pio0",), ("pio1",)) and key in ("pio0", "pio1") and (key,) != known:
            return False
        if i == 1 and known in ("0", "1", "2", "3") and key in ("0", "1", "2", "3") and key != known:
            return False
    return True


def statements_in(nodes):
    for _, ts, body, alt in nodes:
        if ts:
            yield ts
        yield from statements_in(body)
        yield from statements_in(alt)


def nodes_text(nodes):
    for _, ts, body, alt in nodes:
        yield from flatten(ts)
        yield from nodes_text(body)
        yield from nodes_text(alt)


@dataclass
class Config:
    program: str | None
    loc: Location
    base: str = ""
    fields: dict = field(default_factory=dict)

    def copy(self):
        return Config(self.program, self.loc, self.base, self.fields.copy())


class Reader:
    """One candidate execution. Only the selected configuration is committed.

    Calls create fresh scalar environments. Pointer parameters refer to the
    caller's Config, while assignment and pio_sm_init take snapshots. Keep
    pre-init pin changes separate until the PIO and SM are known. Pass the
    ordered stopped-SM operations to the same folder as embedded SDK blocks.
    """

    def __init__(self, index, p, overrides, params, symbols, setters):
        self.index, self.p, self.options, self.params, self.setters = index, p, overrides, params, setters
        self.origin = max(p.meta["origin"], 0)
        constants = {**symbols, **p.meta["publicSymbols"]}
        self.global_env = {
            **constants,
            **{p.name + "_" + k: v for k, v in constants.items()},
            **{p.name + "_offset_" + k: v for k, v in p.meta["publicLabels"].items()},
            p.name + "_wrap": p.meta["wrap"],
            p.name + "_wrap_target": p.meta["wrapTarget"],
            "MHZ": 1000000,
            "NUM_BANK0_GPIOS": 30,
        }
        self.global_env.update({n: ce.Macro(v) for n, v in index.defines.items() if v})
        self.env = self.global_env
        self.refs = {}
        self.shared = {}
        self.writing = None
        self.prior = set()
        self.aliases = {}
        self.pin_widths = {}
        self.inherited = False
        self.target_keys = ()
        self.index_names = {}
        self.cfg = None
        self.target = None
        self.actions = []
        self.errors = []
        self.assumptions = []
        self.running = []
        self.enabled = False
        self.started = False
        self.locations = {}
        self.unknown = {}
        self.pin_uses = set()
        self.nonpin = set()
        self.used = set()
        self.bypass = 0
        self.values = {}
        self.stack = []
        self.tainted = 0
        self.guards = set()
        self.guard_uses = set()
        self.steps = 0
        self.offsets = {}
        self.relocated = {}
        self.stop = False
        self.init = None
        self.used_functions = set()
        self.callbacks = set()
        self.events = []
        self.unknown_preinit = []
        self.before_config = []
        self.unresolved_bits = {}
        self.known_bits = {}
        self.early = []
        self.unrelated = False
        self.returned = False
        self.bindings = set()
        seen = set()
        for head in index.globals:
            key = head[head.index("=") - 1]
            self.assignment(head)
            if key in seen:
                self.global_env[key] = Unknown(str(key))
            seen.add(key)

    def error(self, loc, msg):
        if len(self.errors) >= 256:
            raise ValueError("C diagnostic bound")
        if (loc, msg) not in self.errors:
            self.errors.append((loc, msg))

    def assume(self, loc, msg):
        if len(self.assumptions) >= 1024:
            raise ValueError("C assumption bound")
        rec = loc.record(message=msg)
        if rec not in self.assumptions:
            self.assumptions.append(rec)

    def parameter(self, text):
        return self.params.get(text, self.params.get(norm(text), Unknown(text)))

    def choose(self, test, left, right, loc):
        val = self.value(test)
        self.last_condition = val
        self.nonpin.update(names(val))
        if not unresolved(val):
            return bool(val)

        def programs(ts):
            result = {
                str(t).removesuffix("_program_get_default_config").removesuffix("_program")
                for t in flatten(ts)
                if t.endswith(("_program_get_default_config", "_program"))
            }

            for token in ts:
                funcs = self.index.by_name.get(token, ())
                if len(funcs) == 1 and funcs[0].setup:
                    result.update(programs_of(funcs[0]))
            return result

        a, b = programs(left), programs(right)
        if a and b and ((self.p.name in a) != (self.p.name in b)):
            answer = self.p.name in a
            self.assume(loc, f"{spell(test)} is {str(answer).lower()} to select {self.p.name}")
            return answer
        return None

    def value(self, ts, address=False):
        self.index.spend(len(ts) + len(self.env))
        while len(ts) == 1 and ts[0] == "(":
            ts = ts[0].children
        if not ts:
            return Unknown("<missing>")
        text = spell(ts)
        if len(text) > 4096:
            return Unknown("<long expression>")
        key = norm(text)
        if "?" in ts:
            cut = ts.index("?")
            depth = 0
            for n, t in enumerate(ts[cut + 1 :], cut + 1):
                if t == "?":
                    depth += 1
                if t == ":":
                    if not depth:
                        left, right = ts[cut + 1 : n], ts[n + 1 :]
                        chosen = self.choose(ts[:cut], left, right, t.loc)
                        if chosen is None:
                            return Unknown(*names(self.last_condition))
                        return self.value(left if chosen else right, address)
                    depth -= 1
        if address and self.offsets.get(key) == self.p.name:
            return self.origin
        if address and key in self.relocated:
            return self.relocated[key]
        if key not in self.env and key in self.shared:
            return self.shared[key]
        if key in self.env and not isinstance(self.env[key], ce.Macro):
            return self.env[key]
        if len(ts) == 2 and ts[1] == "(":
            name = ts[0]
            if name.endswith("_program_get_default_config") or name == "pio_get_default_sm_config":
                prog = (
                    None
                    if name == "pio_get_default_sm_config"
                    else name.removesuffix("_program_get_default_config")
                )
                base = norm(spell(ts[1].children))
                if prog:
                    self.offsets[base] = prog
                    if prog == self.p.name:
                        self.started = True
                elif self.stack:
                    self.started = True
                return Config(prog, name.loc, base)
            if name == "pio_add_program":
                args = split(ts[1].children)
                if len(args) == 2:
                    return Unknown(text)
            if (name, len(split(ts[1].children))) in self.index.lookup:
                return self.invoke(name, split(ts[1].children))
        if (text in self.params or key in self.params) and (
            len(ts) == 1 or any(t in ts for t in (".", "->", "[", "("))
        ):
            if key not in self.env:
                return self.parameter(text)
        if len(ts) == 1 and ts[0].startswith("PIO_FIFO_JOIN_"):
            return ts[0].split("_")[-1].lower()
        if key.startswith("clock_get_hz(clk_sys)") and len(ts) == 2:
            return self.options.get("clk_sys_hz", Unknown("clk_sys_hz"))
        local = {**self.params, **self.env}
        for k, m in self.env.items():
            if (
                isinstance(m, ce.Macro)
                and len(m) <= 4096
                and norm(m) in self.params
                and ("->" in m or "." in m)
            ):
                local[k] = self.params[norm(m)]
        if address:
            local.update({k: self.origin for k, v in self.offsets.items() if v == self.p.name})
            local.update(self.relocated)

        def render(tokens):
            out = []
            n = 0
            while n < len(tokens):
                t = tokens[n]
                if NAME.fullmatch(t):
                    end = n + 1
                    while end < len(tokens):
                        if tokens[end] in ("->", ".", "::") and end + 1 < len(tokens):
                            end += 2
                        elif tokens[end] == "[":
                            end += 1
                        else:
                            break
                    is_call = end < len(tokens) and tokens[end] == "("
                    if is_call and not (t.startswith("pio_encode_") or t in ("MIN", "MAX")):
                        end += 1
                    if end > n + 1:
                        part = spell(tokens[n:end])
                        alias = norm(part)
                        val = local.get(alias, self.parameter(part))
                        if alias == "clock_get_hz(clk_sys)":
                            val = self.options.get("clk_sys_hz", Unknown("clk_sys_hz"))
                        if address and self.offsets.get(alias) == self.p.name:
                            val = self.origin
                        temp = f"_expr_{len(local)}"
                        local[temp] = val
                        out.append(temp)
                        n = end
                        continue
                if t.space and n and t == "int":
                    out.append(" ")
                if t == "(":
                    out.append("(" + render(t.children) + ")")
                else:
                    out.append(str(t))
                n += 1
            return "".join(out)

        try:
            expr = render(ts)
            return ce.integer(expr, local)
        except Unknown as e:
            # The scalar evaluator stops at its first missing operand.
            # For eager expressions retain the remaining bound unknowns
            # too (for example both GPIO samples in an encoded SET).
            if not any(op in expr for op in ("&&", "||", "?")):
                missing = names(e).copy()
                for identifier in NAME.findall(expr):
                    missing.update(names(local.get(identifier)))
                return Unknown(*missing)
            return e
        except ERROR:
            return Unknown(text)

    def assignment(self, ts):
        if "=" not in ts:
            return
        i = ts.index("=")
        lhs, rhs = ts[:i], ts[i + 1 :]
        if not lhs or not rhs:
            return
        decl = len(lhs) > 1 and not any(t in lhs for t in (".", "->", "[", "::"))
        key = str(lhs[-1]) if decl else norm(spell(lhs))
        loc = ts[i].loc
        if self.started and not self.enabled:
            for name, args in calls(rhs):
                if (
                    name in HARMLESS
                    or name.startswith("pio_encode_")
                    or name.endswith("_program_get_default_config")
                    or name in ("pio_get_default_sm_config", "MIN", "MAX")
                ):
                    continue
                if name == rhs[0] and len(rhs) == 2 and (name, len(args)) in self.index.lookup:
                    continue
                if name in self.options.get("ignore_calls", []):
                    self.assume(loc, "Ignored call " + name)
                else:
                    self.error(loc, "Unmodeled setup call " + name)
        if key.endswith("input_sync_bypass"):
            self.sync(self.value(rhs), MASK, loc)
            return
        if isinstance(self.env.get(str(lhs[0])), Config) and ("." in lhs or "->" in lhs):
            self.error(loc, "Direct configuration member write")
            return
        if self.cfg and not self.enabled and self.stack and key in self.bindings:
            self.error(loc, "PIO or SM binding changed")
            self.stop = True
            return
        # Offset aliases, like scalars, are point-in-time bindings. A later
        # write must not continue to relocate the old program address.
        if key in self.offsets and key != norm(spell(rhs)):
            self.offsets.pop(key)
        self.relocated.pop(key, None)
        if rhs[0] == "pio_get_index" and len(rhs) == 2:
            self.index_names[key] = norm(spell(rhs[1].children))
        if rhs[0] == "pio_add_program" and len(rhs) > 1:
            args = split(rhs[1].children)
            if len(args) == 2:
                prog = norm(spell(args[1])).removesuffix("_program")
                self.offsets[key] = prog
        if norm(spell(rhs)) in self.offsets:
            self.offsets[key] = self.offsets[norm(spell(rhs))]
        val = self.value(rhs)
        if (
            unresolved(val)
            and "const" in lhs
            and not any((n, len(a)) in self.index.lookup for n, a in calls(rhs))
        ):
            self.relocated[key] = self.value(rhs, True)
        if decl and "static" in lhs and "const" not in lhs and "constexpr" not in lhs:
            if isinstance(val, Config):
                self.error(loc, "Mutable static configuration object")
            val = Unknown(key)
        if self.tainted and not (decl and "const" in lhs):
            if isinstance(val, Config):
                self.error(loc, "Conditional assignment to a configuration object")
            else:
                val = Unknown(key)
        if decl and isinstance(val, (int, float)):
            try:
                val = cast(lhs[:-1], val)
            except ERROR:
                val = Unknown(key)
        if isinstance(val, Config) and lhs[0] == "*" and isinstance(self.env.get(key), Config):
            target = self.env[key]
            target.program, target.loc, target.base, target.fields = (
                val.program,
                val.loc,
                val.base,
                val.fields.copy(),
            )
            val = target
        elif isinstance(val, Config) and "*" not in lhs and "&" not in lhs and rhs[0] != "&":
            val = val.copy()
        if key in self.env and not decl and self.cfg and not self.enabled and key in self.refs:
            self.error(loc, "Reassigned setup alias")
            self.stop = True
        if len(rhs) == 1 and NAME.fullmatch(rhs[0]):
            self.refs[key] = str(rhs[0])
            if not decl:
                self.aliases[key] = str(rhs[0])
        elif key in self.aliases:
            del self.aliases[key]
        if decl and unresolved(val) and len(rhs) > 1 and not self.tainted and "static" not in lhs:
            # Bind a runtime result at its definition, never at every later
            # use of a name that may have been reassigned or shadowed.
            if key in self.params:
                val = cast(lhs[:-1], self.params[key])
            elif any(t == "(" for t in flatten(rhs)) and "clk_sys_hz" not in names(val):
                val = Unknown(key, *names(val))
                self.nonpin.add(key)
        self.env[key] = val
        if not decl and key in self.index.global_names:
            self.global_env[key] = val
        if self.writing == key and isinstance(val, Config):
            self.shared[key] = val

    def record(self, k, v, loc):
        if self.tainted and k != "sync_mask":
            v = Unknown(*self.guards, *names(v))
        if unresolved(v):
            self.unknown[k] = names(v)
            if k in PIN_KEYS:
                self.pin_uses.update(names(v))
            elif k not in ("initial_pins", "initial_dirs", "sync_mask", "output_invert"):
                self.nonpin.update(names(v))
            v = None
        else:
            self.unknown.pop(k, None)
            if k in PIN_KEYS and isinstance(v, int):
                self.used.add(v)
        self.values[k] = int(v) if isinstance(v, ce.Number) else v
        self.locations[k] = loc

    def sync(self, data, mask, loc):
        if self.tainted or unresolved(mask):
            self.bypass = MASK
        else:
            self.bypass = ((self.bypass & ~mask) | (mask if unresolved(data) else data & mask)) & MASK
        self.locations["sync_mask"] = loc
        if names(mask) | names(data):
            self.unknown["sync_mask"] = names(mask) | names(data)

    def setting(self, obj, name, args, loc, live=False):
        if name == "in_pin_count":
            return
        keys = self.setters.get(name)
        if name in ("clkdiv_int_frac", "clkdiv_int_frac8"):
            keys = ("clkdiv",)
            vals = [self.value(a) for a in args]
            if len(vals) != 2:
                keys = None
            elif any(map(unresolved, vals)):
                vals = [Unknown(*set().union(*map(names, vals)))]
            elif (
                not all(isinstance(v, int) for v in vals)
                or vals[0] not in range(65537)
                or vals[1] not in range(256)
                or (vals[0] in (0, 65536) and vals[1])
            ):
                self.error(loc, "Invalid integer or fractional divider")
                return
            else:
                vals = [(vals[0] or 65536) + vals[1] / 256]
        else:
            if name == "wrap":
                keys = ("wrap_target", "wrap")
            if name == "sideset":
                keys = ("side_size", "side_opt", "side_dirs")
            vals = [self.value(a, address=name == "wrap") for a in args]
        if not keys or len(vals) != len(keys):
            if live:
                self.error(loc, "Unmodeled SM setting " + name)
            obj.fields["unsupported"] = (name, loc)
            return
        for k, v in zip(keys, vals):
            if (
                k in PIN_KEYS
                and len(names(v))
                and any(t in ("<<", ">>", "*", "/", "%", "&", "|", "^") for t in flatten(args[keys.index(k)]))
            ):
                self.nonpin.update(names(v))
            if self.tainted:
                v = Unknown(*self.guards, *names(v))
            if not unresolved(v):
                if k in ("out_right", "in_right", "autopush", "autopull", "side_opt", "side_dirs"):
                    v = bool(v)
                if k.endswith("_threshold") and not v:
                    v = 32
                if k == "clkdiv" and name == "clkdiv":
                    v = ce.single(v)
                    if 1 <= v < 65536:
                        v = int(ce.single(v + 0.5 / 256) * 256) / 256
            if not live and k in obj.fields and obj.fields[k][0] != v:
                v = Unknown(*names(v))
            obj.fields[k] = (v, loc)
            if live:
                if k in ("set_base", "set_count", "side_base") and any(a[1] == "exec" for a in self.actions):
                    self.error(loc, "Changing a pin window after injected setup needs review")
                self.record(k, v, loc)

    def pins(self, name, vals, loc):
        direction = "pindirs" in name
        k = "initial_dirs" if direction else "initial_pins"
        unknown = set().union(*map(names, vals))
        if name == "consecutive_pindirs" and len(vals) == 3:
            pin, count, high = vals
            self.pin_uses.update(names(pin))
            self.nonpin.update(names(count) | names(high))
            if not unresolved(count) and 1 <= count <= 30:
                for param in names(pin):
                    self.pin_widths[param] = max(self.pin_widths.get(param, 1), count)
                if not unresolved(pin):
                    self.used.update(range(pin, pin + count))
            if unknown:
                if high == 0 and not self.values.get(k):
                    return
            elif 0 <= pin < 30 and 0 <= count <= 30 - pin:
                mask = ((1 << count) - 1) << pin
                data = mask if high else 0
            else:
                self.error(loc, "Invalid pin direction window")
                return
        elif len(vals) in (1, 2):
            data = vals[0]
            mask = vals[1] if len(vals) == 2 else MASK
        else:
            self.error(loc, "Malformed pin write")
            return
        prev = self.known_bits.get(k, 0)
        if unknown:
            self.unresolved_bits[k] = MASK
            self.record(k, Unknown(*unknown), loc)
            return
        mask &= MASK
        if self.tainted:
            self.unresolved_bits[k] = self.unresolved_bits.get(k, 0) | mask
        else:
            self.unresolved_bits[k] = self.unresolved_bits.get(k, 0) & ~mask
        self.known_bits[k] = (prev & ~mask) | (data & mask)
        self.record(
            k, Unknown(*self.unknown.get(k, ())) if self.unresolved_bits[k] else self.known_bits[k], loc
        )
        if self.cfg:
            self.actions.append((loc, k, (mask, data & mask)))

    def begin(self, args, loc):
        if len(args) != 4:
            self.error(loc, "Malformed initializer")
            return
        target = tuple(identity(self.value(a)) for a in args[:2])
        key = norm(spell(args[3]))
        obj = self.env.get(key, self.shared.get(key))
        if not isinstance(obj, Config):
            if key in ("NULL", "nullptr", "0"):
                obj = Config(None, loc)
            elif self.stack[-1].name == "<fragment>":
                obj = Config(self.p.name, loc)
            else:
                self.error(loc, "Unknown configuration object " + key)
                obj = Config(None, loc)
        if obj.program == "":
            self.error(loc, "Configuration object has no known initializer")
        program = obj.program or self.offsets.get(norm(spell(args[2])))
        target_keys = tuple(norm(spell(a)) for a in args[:2])
        if target in self.prior:
            self.error(loc, "Second initializer of the same state machine")
            self.stop = True
            return
        self.prior.add(target)
        if program and program != self.p.name:
            self.unrelated = True
            if not self.has_jump(target_keys):
                return
            self.inherited = True
            self.assume(loc, f"Inherit the SM configuration of {program} for injected jumps to {self.p.name}")
        if self.cfg:
            self.error(loc, "Several state machines initialized for the same program")
            self.stop = True
            return
        if obj.program is None and not program and len(self.index.programs) > 1:
            self.error(loc, "Cannot identify the program of a generic configuration")
        self.target_keys = target_keys
        self.init = self.stack[-1]
        self.cfg = obj.copy()
        self.target = target
        self.bindings = {norm(spell(a)) for a in args[:2]}
        self.started = True
        if self.tainted:
            self.error(loc, "Unknown condition controls SM initialization")
            self.guard_uses.update(self.guards)
        for where, name, arguments in self.before_config:
            if any(k in target_keys or v in target for k, v in arguments):
                self.assume(where, f"Pre-configuration call {name} does not change the selected SM setup")
        for where, name, n in self.unknown_preinit:
            if any(pair == target for pair, *_ in self.events[:n]):
                if name in self.options.get("ignore_calls", []):
                    self.assume(where, "Ignored call " + name)
                else:
                    self.error(where, "Unmodeled setup call " + name)
        for pair, keys, operation, vals, where, conditional in self.events:
            if pair != target and keys != target_keys:
                continue
            saved = self.tainted
            self.tainted = conditional
            self.pins(operation, vals, where)
            self.tainted = saved
        for k, (val, where) in obj.fields.items():
            if k == "unsupported":
                self.error(where, "Unmodeled SM setting " + val)
            else:
                self.record(k, val, where)
        entry = self.value(args[2], True)
        if self.inherited:
            entry = self.origin
        self.record("entry", entry if unresolved(entry) else entry - self.origin, loc)
        sm = self.value(args[1])
        if isinstance(sm, int):
            self.record("sm", sm, loc)
        if not any(
            msg.startswith(("Unknown configuration", "Configuration object")) for _, msg in self.errors
        ):
            self.locations.setdefault("defaults", obj.loc)
        self.actions = [(where, "exec", value) for pair, where, value in self.early if pair == target]
        # sm_init issues an unconditional JMP. Mandatory side-set sees zero.
        side = self.p.meta["sideset"]
        if side and not side["optional"] and self.values.get("side_base") is not None:
            base = self.values["side_base"]
            if base in range(30):
                k = "initial_dirs" if side["pindirs"] else "initial_pins"
                if self.values.get(k):
                    self.record(k, self.values[k] & ~(((1 << side["size"]) - 1) << base), loc)

    def jump(self, args):
        text = norm(spell(args[2]))
        if text.startswith("pio_encode_jmp(") and text.endswith(")"):
            text = text[len("pio_encode_jmp(") : -1]
        return self.offsets.get(text)

    def has_jump(self, keys):
        for f in self.index.functions:
            for name, args in f.calls:
                if name.startswith("pio_sm_exec") and len(args) == 3 and self.jump(args) == self.p.name:
                    if tuple(norm(spell(a)) for a in args[:2]) == keys:
                        return True
        return False

    def host_instruction(self, loc, args):
        expr = spell(args[2])
        jump = self.jump(args)
        if jump and jump != self.p.name:
            self.error(loc, "Injected jump to another program")
            return
        v = self.value(args[2], True)
        if unresolved(v) and self.cfg:
            # An array of offsets indexed by pio_get_index(pio) may be
            # referenced from a second method via that object's saved PIO.
            for idx, pio in self.index_names.items():
                base = self.cfg.base.replace("[" + idx + "]", "[pio_get_index(" + norm(spell(args[0])) + ")]")
                if pio == self.target_keys[0] and norm(expr) == "pio_encode_jmp(" + base + ")":
                    v = self.origin
        if unresolved(v):
            self.unknown.setdefault("host_exec", set()).update(names(v))
            self.nonpin.update(names(v))
        if self.inherited and jump == self.p.name:
            self.locations["entry"] = loc
        self.running.append((loc, v, expr))

    def handle(self, call, args):
        loc = call.loc
        name = str(call)
        if name == "pio_sm_init":
            self.begin(args, loc)
            return
        if name.startswith("sm_config_set_"):
            if not args:
                self.error(loc, "Malformed SDK setter")
                return
            key = norm(spell(args[0]))
            obj = self.env.get(key)
            if not isinstance(obj, Config):
                obj = Config(self.p.name if self.stack[-1].name == "<fragment>" else "", loc)
                self.env[key] = obj
            if obj.program == self.p.name:
                self.started = True
            self.setting(obj, name[14:], args[1:], loc)
            return
        if name == "hw_set_bits" and len(args) == 2 and "input_sync_bypass" in args[0]:
            v = self.value(args[1])
            self.sync(v, v, loc)
            return
        if name.startswith("pio_set_input_sync_bypass"):
            if len(args) == 3 and "with_mask" in name:
                self.sync(self.value(args[1]), self.value(args[2]), loc)
            else:
                self.sync(Unknown(), Unknown(), loc)
            return
        if name == "gpio_set_outover" and len(args) == 2:
            pin, mode = map(self.value, args)
            self.pin_uses.update(names(pin))
            self.nonpin.update(names(mode))
            prev = self.values.get("output_invert", 0)
            if pin not in range(30) or mode not in (0, 1) or prev is None:
                self.record("output_invert", Unknown(*names(pin), *names(mode)), loc)
            else:
                self.record("output_invert", (prev & ~(1 << pin)) | mode << pin, loc)
            return
        if name.startswith(("gpio_set_oeover", "gpio_set_inover")):
            self.error(loc, "Unsupported GPIO override")
            return
        if name in self.index.noops:
            return
        if name in HARMLESS and (name, len(args)) not in self.index.lookup:
            return
        if (
            name == "hw_set_bits"
            and args
            and any(t in ("inte0", "inte1", "irq0_inte", "irq1_inte") for t in args[0])
        ):
            return
        if name.startswith("hw_") and args and any(t in ("instr_mem", "sm") for t in flatten(args[0])):
            self.error(loc, "Direct PIO register write")
            return
        if not self.started and name in ("gpio_init", "gpio_put", "gpio_set_dir"):
            return
        if not name.startswith("pio_sm_"):
            if (name, len(args)) in self.index.lookup:
                self.invoke(call, args)
            elif not self.started and self.events:
                self.unknown_preinit.append((loc, name, len(self.events)))
            elif self.started and not self.enabled:
                if name in self.options.get("ignore_calls", []):
                    self.assume(loc, "Ignored call " + name)
                else:
                    self.error(loc, "Unmodeled setup call " + name)
                    self.stop = True
            return
        if len(args) < 2:
            self.error(loc, "Malformed SDK call")
            return
        target = tuple(identity(self.value(a)) for a in args[:2])
        keys = tuple(norm(spell(a)) for a in args[:2])
        op = name.removeprefix("pio_sm_")
        operands = args[:2]
        args = args[2:]
        if target in self.prior and target != self.target:
            return
        if self.cfg and target != self.target:
            if (
                self.enabled
                and possible_same(self.target, operands)
                and (op.startswith("exec") or op.startswith("set_") and op != "set_enabled")
            ):
                self.error(loc, "Unproven runtime SM target in " + name)
            if not self.enabled:
                self.error(loc, "Mismatched PIO or SM in " + name)
                self.stop = True
            return
        if op == "set_enabled" and not self.cfg and args and self.value(args[0]) == 0:
            return
        if self.enabled:
            if op.startswith("exec") and args:
                self.host_instruction(loc, [[], [], args[0]])
            elif op in ("put", "put_blocking") and args:
                self.nonpin.update(names(self.value(args[0])))
            elif op == "set_enabled" and self.value(args[0]):
                self.error(loc, "Repeated enable")
            elif op.startswith("set_") and op != "set_enabled":
                self.error(loc, "Runtime SM reconfiguration")
            return
        if self.tainted and not op.startswith("set_"):
            self.guard_uses.update(self.guards)
            self.error(loc, "Unknown condition controls " + name)
            self.stop = True
            return
        if op.startswith(("set_pins", "set_pindirs", "set_consecutive_pindirs")):
            vals = [self.value(a) for a in args]
            if self.cfg or self.stack[-1].name == "<fragment>":
                self.pins(op[4:], vals, loc)
            else:
                self.events.append((target, keys, op[4:], vals, loc, self.tainted))
        elif not self.cfg:
            if op in ("put", "put_blocking", "clear_fifos", "restart"):
                return
            if (
                op == "exec"
                and self.stack[-1].name != "<fragment>"
                and not self.p.meta["sideset"]
                and len(args) == 1
            ):
                v = self.value(args[0])
                if isinstance(v, int) and v >> 8 == 0xE0 and (v >> 5) & 7 in (1, 2):
                    self.early.append((target, loc, v))
                    return
            self.error(loc, "Operation before selected initializer: " + name)
        elif op == "set_enabled" and len(args) == 1:
            v = self.value(args[0])
            if unresolved(v) or self.tainted:
                self.nonpin.update(names(v))
                self.guard_uses.update(self.guards | names(v))
                self.error(loc, "Unknown enable state")
                self.stop = True
            elif v:
                self.enabled = True
        elif op.startswith("set_"):
            self.setting(self.cfg, op[4:], args, loc, True)
        elif op in ("restart", "clear_fifos"):
            self.actions.append((loc, op, None))
        elif op in ("exec", "put", "put_blocking") and len(args) == 1:
            val = self.value(args[0], op == "exec")
            self.nonpin.update(names(val))
            preloads = {"initial_osr", "initial_x", "initial_y", "initial_isr"}.intersection(self.options)
            if unresolved(val) and op.startswith("put") and preloads:
                # Keep the FIFO operation and its count even when the word
                # is unknown. Only final, independently supplied data may
                # replace its effects on the startup registers.
                self.actions.append((loc, "put", val))
                self.locations["startup"] = loc
                return
            if (
                preloads
                and unresolved(val)
                and op == "exec"
                and len(args[0]) == 2
                and args[0][0] == "pio_encode_set"
            ):
                parts = split(args[0][1].children)
                if len(parts) == 2 and self.value(parts[0]) in (1, 2) and unresolved(self.value(parts[1])):
                    self.actions.append((loc, "set_unknown", (self.value(parts[0]), val)))
                    self.locations["startup"] = loc
                    return
            if not isinstance(val, int) or op == "exec" and val not in range(65536):
                missing = names(val).copy()
                if op.startswith("put") and unresolved(val):
                    missing.add(spell(args[0]))
                self.record("startup", Unknown(*missing), loc)
                self.error(loc, "Unknown or invalid startup operand in " + name)
                self.stop = True
                return
            self.actions.append((loc, "exec" if op == "exec" else "put", int(val) & 0xFFFFFFFF))
            self.locations["startup"] = loc
        else:
            self.error(loc, "Unmodeled SM operation " + name)

    def invoke(self, name, args):
        found = self.index.lookup.get((str(name), len(args)), [])
        if len(found) != 1:
            self.error(name.loc, "Ambiguous helper " + name)
            return Unknown(str(name))
        f = found[0]
        if len(args) != len(f.args):
            self.error(name.loc, "Unresolved default arguments in " + name)
            return Unknown(str(name))
        actual = [self.value(a) for a in args]
        targets = programs_of(f)
        if (
            "pio_sm_init" in f.names
            and targets
            and self.p.name not in targets
            and self.p.name + "_program" not in f.names
        ):
            # An adjacent setup on another SM is independent. Still detect
            # a second init of our SM through a helper.
            bindings = {a[-1]: identity(v) for a, v in zip(f.args, actual) if a}
            for op, parts in f.calls:
                if op == "pio_sm_init" and len(parts) >= 2:
                    pair = tuple(bindings.get(norm(spell(a)), identity(self.value(a))) for a in parts[:2])
                    if pair == self.target:
                        self.error(op.loc, "Second initializer of the same state machine")
                    self.prior.add(pair)
            return Unknown(str(name))
        result = self.run(f, actual)
        for obj in [*actual, result]:
            if not isinstance(obj, Config) or not obj.program:
                continue
            for arg, param in zip(args, f.args):
                if param and obj.base == param[-1]:
                    obj.base = norm(spell(arg))
                    break
            self.offsets[obj.base] = obj.program
        return result

    def run(self, f, actual=None):
        if f in self.stack or len(self.stack) >= 6:
            self.error(f.loc, "Recursive or deep setup call")
            self.stop = True
            return Unknown(f.name)
        self.used_functions.add(f)
        if f.jumps:
            self.error(f.jumps[0].loc, "goto or label in followed function " + f.name)
        if f.template:
            self.error(f.loc, "Template specialization is unresolved for " + f.name)
        if len(self.index.lookup.get((f.name, len(f.args)), ())) > 1 and f.name != "<fragment>":
            self.error(f.loc, "Ambiguous overload of " + f.name)
        old = self.env
        oldrefs = self.refs
        old_offsets, old_relocated = self.offsets, self.relocated
        if self.stack:
            self.offsets = {k: v for k, v in self.offsets.items() if "." in k or "->" in k}
            self.relocated = {}
        self.refs = {}
        parent_return = self.returned
        self.returned = False
        self.stack.append(f)
        self.env = self.global_env.copy()
        for key in self.index.global_names:
            if key in self.shared:
                self.env[key] = self.shared[key]
        for key in self.index.macro_files.get(f.loc.file, ()):
            self.env.pop(key, None)
        for key, val in f.defines.items():
            self.env[key] = ce.Macro(val) if val else Unknown(key)
        for n, arg in enumerate(f.args):
            if not arg:
                continue
            key = str(arg[-1])
            v = actual[n] if actual else self.parameter(key)
            if isinstance(v, (int, float)):
                v = cast(arg[:-1], v)
            if isinstance(v, Config) and "*" not in arg and "&" not in arg:
                v = v.copy()
            self.env[key] = v
            if isinstance(v, Config) and v.base:
                self.offsets[v.base] = v.program
        if not f.args and f.name == "<fragment>":
            self.env.update(self.params)
        if (
            self.p.name + "_program_get_default_config" in f.names
            or self.p.name + "_program" in f.names
            or f.owner == self.p.name
        ):
            for note in f.notes:
                if note not in self.assumptions:
                    self.assumptions.append(note)
        ret = self.walk(f.body)
        if f.name != "<fragment>":
            self.env = old
            for key in self.index.global_names:
                if key in self.global_env and key not in self.env:
                    self.env[key] = self.global_env[key]
            self.refs = oldrefs
            if len(self.stack) > 1:
                old_offsets.update({k: v for k, v in self.offsets.items() if "." in k or "->" in k})
                if self.cfg and self.cfg.base in self.offsets:
                    old_offsets[self.cfg.base] = self.offsets[self.cfg.base]
                self.offsets, self.relocated = old_offsets, old_relocated
        self.returned = parent_return
        self.stack.pop()
        return ret if ret is not None else Unknown(f.name)

    def check_expression(self, kind, ts):
        """Account for effects the scalar evaluator cannot execute.

        A standalone call goes to handle(). A complete helper RHS can go
        through value(). No embedded SDK operation may silently become an
        opaque scalar, even after enable or inside a lambda.
        """
        parts = list(flatten(ts))
        self.index.spend(len(parts))
        found = list(calls(ts))
        called = {id(name) for name, _ in found}
        for i, t in enumerate(parts):
            if sdk_effect(t) and id(t) not in called:
                self.error(t.loc, "Indirect use of SDK operation " + t)
            if t in self.index.macros:
                self.error(t.loc, "PIO effects inside macro " + t)
            if t in self.index.effects and t in self.index.by_name and id(t) not in called:
                self.callbacks.add(t)
            if t in self.index.effects and i + 1 < len(parts) and parts[i + 1] == "<":
                self.error(t.loc, "Unresolved template call " + t)
        if writes_register(ts):
            self.error(ts[0].loc, "Direct PIO register write")
        if not self.enabled and (
            any(t in MUTATIONS or t == "=" for tok in ts for t in flatten(tok.children))
            or kind in ("if", "while", "do", "switch")
            and (MUTATIONS.intersection(ts) or "=" in ts)
        ):
            self.error(ts[0].loc, "Embedded mutation in a setup expression")
        outer = None
        direct = kind == "simple" and len(ts) >= 2 and ts[-1] == "(" and "=" not in ts and ts[0] != "return"
        if direct and (len(ts) == 2 or ts[-3] in ("::", "->", ".")):
            outer = ts[-2]
        rhs = ts[ts.index("=") + 1 :] if "=" in ts else ts[1:] if ts[0] == "return" else ts
        for name, args in found:
            if (
                not self.started
                and name not in HARMLESS
                and not sdk_effect(name)
                and not (
                    name.startswith("pio_encode_")
                    or name.endswith("_get_default_config")
                    or (name, len(args)) in self.index.lookup
                )
            ):
                arguments = []
                for a in args:
                    while len(a) == 1 and a[0] == "(":
                        a = a[0].children
                    key = norm(spell(a))
                    if not key:
                        continue
                    value = identity(self.env.get(key, Unknown(key)))
                    arguments.append((key, value))
                if arguments:
                    self.before_config.append((name.loc, name, arguments))
            if name is outer:
                if (
                    name in self.index.effects
                    and (name, len(args)) not in self.index.lookup
                    and not sdk_effect(name)
                ):
                    self.error(name.loc, "Unresolved call to PIO helper " + name)
                continue
            if sdk_effect(name) or name in self.index.effects:
                if (
                    not sdk_effect(name)
                    and len(rhs) == 2
                    and rhs[0] is name
                    and (name, len(args)) in self.index.lookup
                ):
                    continue
                self.error(name.loc, "Nested PIO operation cannot be ordered: " + name)

    def walk(self, nodes):
        for node_index, (kind, ts, body, alt) in enumerate(nodes):
            self.steps += 1
            if self.steps > 6000:
                raise ValueError("statement work bound")
            if self.stop or self.returned:
                break
            if self.writing in self.shared and any(
                x == "pio_sm_init" or any(g.setup for g in self.index.by_name.get(x, ())) for x in ts
            ):
                break
            if kind == "block":
                # Declarations shadow only within this block. Assignments to
                # outer objects, including configuration pointers, survive.
                shadow = {}
                for typ, parts, _, _ in body:
                    if (
                        typ == "simple"
                        and parts
                        and parts[0]
                        in (*ce.TYPES, "const", "constexpr", "static", "float", "auto", "pio_sm_config")
                    ):
                        k = parts[parts.index("=") - 1] if "=" in parts else parts[-1]
                        shadow[k] = self.env.get(k)
                v = self.walk(body)
                for key, previous in shadow.items():
                    if previous is None:
                        self.env.pop(key, None)
                    else:
                        self.env[key] = previous
                if self.returned:
                    return v
                continue
            if not ts:
                continue
            loc = ts[0].loc
            if kind == "simple" and "," in ts and ts[0] != "return":
                # Each complete expression before a comma is sequenced.
                # Multiple declarators are not a list of calls.
                if all(len(part) == 2 and part[1] == "(" for part in split(ts)):
                    self.walk([("simple", part, [], []) for part in split(ts)])
                else:
                    self.error(loc, "Unresolved comma expression or declaration")
                continue
            self.check_expression(kind, ts)
            if kind == "simple" and ts[0] in ("break", "continue") and not self.enabled:
                self.error(loc, "Unresolved loop control: " + ts[0])
            if (
                kind == "simple"
                and ts[0] == "return"
                and not self.enabled
                and any(sdk_effect(t) or t in self.index.effects for t in nodes_text(nodes[node_index + 1 :]))
            ):
                self.error(loc, "Return bypasses later setup operations")
            if kind == "macro":
                key, val = macro(ts[0])
                if key:
                    self.env[key] = ce.Macro(val) if val else Unknown(key)
            elif kind == "if":
                a, b = list(nodes_text(body)), list(nodes_text(alt))
                if self.started and not self.enabled:
                    for name, args in calls(ts):
                        if name not in HARMLESS and (name, len(args)) not in self.index.lookup:
                            if name in self.options.get("ignore_calls", []):
                                self.assume(name.loc, "Ignored call " + name)
                            else:
                                self.error(name.loc, "Unmodeled setup call " + name)
                choice = self.choose(ts, a, b, loc)
                test_value = self.last_condition
                if choice is None:
                    for arm, select, branch in ((a, False, body), (b, True, alt)):
                        while len(branch) == 1 and branch[0][0] == "block":
                            branch = branch[0][2]
                        if not branch or not branch[-1][1] or branch[-1][1][0] != "return":
                            continue
                        if len(branch[-1][1]) > 1 and branch[-1][1][1] in ("true", "SUCCESS"):
                            continue
                        if (
                            "return" in arm
                            and arm.count("return") == 1
                            and "if" not in arm
                            and not any(t.startswith(("pio_sm_", "sm_config_set_")) for t in arm)
                            and (
                                not self.started
                                or (
                                    self.cfg
                                    and "pio_sm_set_enabled" not in self.stack[-1].names
                                    and any(t.startswith("ERR") for t in arm)
                                )
                            )
                        ):
                            choice = select
                            self.assume(loc, "Setup continues past error return for " + spell(ts))
                            break
                if choice is None and not self.started and "__unknown_preprocessor" not in ts:
                    # Assume entry into the whole setup, never the outcome
                    # of a test which only controls a setter or the enable.
                    for arm, other, other_nodes, select in ((a, b, alt, True), (b, a, body, False)):
                        if not any(
                            t == "pio_sm_init" or any(f.setup for f in self.index.by_name.get(t, ()))
                            for t in arm
                        ):
                            continue
                        if any(
                            sdk_effect(t) or t in self.index.effects or t.endswith("_get_default_config")
                            for t in other
                        ):
                            continue
                        if any(writes_register(stmt) for stmt in statements_in(other_nodes)):
                            continue
                        if any(
                            name not in HARMLESS or name in self.index.effects
                            for stmt in statements_in(other_nodes)
                            for name, _ in calls(stmt)
                        ):
                            continue
                        choice = select
                        self.assume(
                            loc, f"{spell(ts)} is {str(select).lower()} to enter the whole initialization"
                        )
                        break
                if choice is not None:
                    result = self.walk(body if choice else alt)
                    if self.returned:
                        return result
                else:
                    prior = self.guards
                    self.guards = prior | names(test_value)
                    self.tainted += 1
                    for branch in (body, alt):
                        self.walk(branch)
                        if self.returned and not self.enabled:
                            self.error(loc, "Conditional return during setup")
                        self.returned = False
                    self.tainted -= 1
                    self.guards = prior
            elif kind == "do" and self.value(ts) == 0:
                result = self.walk(body)
                if self.returned:
                    return result
            elif kind in ("for", "while", "do", "switch", "unsupported"):
                terms = split(ts, ";")
                tokens = list(nodes_text(body))
                if kind in ("switch", "unsupported") and any(
                    sdk_effect(t) or t in self.index.effects or t == "return" for t in tokens
                ):
                    self.error(loc, "Unresolved control flow in " + kind)
                around = (
                    kind in ("for", "while")
                    and not self.cfg
                    and not self.started
                    and (
                        "pio_sm_init" in tokens
                        or any(f.setup for t in tokens for f in self.index.by_name.get(t, ()))
                    )
                )
                bounded = False
                if kind == "for" and len(terms) == 3 and "=" in terms[0]:
                    var = terms[0][terms[0].index("=") - 1]
                    self.assignment(terms[0])
                    if norm(spell(terms[2])) in (var + "++", "++" + var) and not around:
                        for n in range(33):
                            test = self.value(terms[1])
                            if unresolved(test):
                                break
                            if not test:
                                bounded = True
                                break
                            if n == 32:
                                break
                            self.walk(body)
                            if self.stop or self.returned:
                                return
                            if not isinstance(self.env.get(var), int):
                                break
                            self.env[var] += 1
                    if not bounded:
                        self.env[var] = Unknown(str(var))
                if bounded:
                    continue
                if around:
                    self.assume(loc, "One pass through the setup loop")
                    if kind == "for" and terms[0] and "=" not in terms[0]:
                        self.env[str(terms[0][-1])] = Unknown(str(terms[0][-1]))
                else:
                    self.tainted += 1
                self.walk(body)
                self.returned = False
                if not around:
                    self.tainted -= 1
            elif ts[0] == "return":
                if self.cfg and not self.enabled and "pio_sm_set_enabled" in self.stack[-1].names:
                    self.error(loc, "Early return before enable")
                result = self.value(ts[1:]) if len(ts) > 1 else None
                self.returned = True
                return result
            elif "|=" in ts and "input_sync_bypass" in ts:
                v = self.value(ts[ts.index("|=") + 1 :])
                self.sync(v, v, loc)
            elif "=" in ts:
                self.assignment(ts)
            elif len(ts) >= 2 and ts[-1] == "(" and NAME.fullmatch(ts[-2]):
                self.handle(ts[-2], split(ts[-1].children))
            elif "pio_sm_config" in ts:
                self.env[str(ts[-1])] = Config("", loc)
            elif ts[0] in ce.TYPES or ts[0] in ("float", "double", "auto"):
                self.env[str(ts[-1])] = Unknown(str(ts[-1]))
            elif MUTATIONS.intersection(ts):
                idx = next(i for i, t in enumerate(ts) if t in MUTATIONS)
                lhs = ts[:idx] if idx else ts[1:]
                key = norm(spell(lhs))
                if (
                    self.cfg
                    and not self.enabled
                    and (
                        key in self.bindings
                        or not lhs
                        or lhs[0] == "*"
                        or "->" in lhs
                        or "." in lhs
                        or isinstance(self.env.get(key), Config)
                    )
                ):
                    self.error(loc, "Mutation during setup")
                    self.stop = True
                self.env[key] = Unknown(key)
            elif self.cfg and not self.enabled and len(ts) > 1:
                self.error(loc, "Unmodeled statement in setup")
                self.stop = True

    def finish(self, root):
        if not self.cfg and root.name == "<fragment>":
            for obj in self.env.values():
                if isinstance(obj, Config):
                    for k, (v, loc) in obj.fields.items():
                        self.record(k, v, loc)
        if self.cfg:
            ss = self.p.meta["sideset"]
            defaults = self.cfg.program == self.p.name
            expected = (ss["size"], bool(ss["optional"]), bool(ss["pindirs"])) if ss else (0, False, False)
            layout = tuple(
                self.values.pop(k, expected[n] if defaults else (0, False, False)[n])
                for n, k in enumerate(("side_size", "side_opt", "side_dirs"))
            )
            if layout != expected:
                self.error(self.cfg.loc, "Side-set configuration differs from the program")
            wrap = (self.p.meta["wrapTarget"] + self.origin, self.p.meta["wrap"] + self.origin)
            actual = tuple(
                self.values.pop(k, wrap[n] if defaults else (0, 31)[n])
                for n, k in enumerate(("wrap_target", "wrap"))
            )
            if actual != wrap:
                last = self.p.words[-1]
                if (
                    None in actual
                    or last & 0xE0E0
                    or self.p.meta["wrap"] != len(self.p.words) - 1
                    or self.origin <= actual[1] < self.origin + len(self.p.words) - 1
                ):
                    self.error(self.cfg.loc, "Wrap differs on a possible fall-through")
            runtime_calls = self.index.external_callers(self.used_functions, self.callbacks)
            for f in self.index.functions:
                # A helper visited during initialization may ALSO be
                # called by an unrelated runtime entry point.
                if f in self.used_functions and (f.setup or f.name not in runtime_calls):
                    continue
                # Only the target of a separate initializer is accounted
                # for by that initializer. Other operations in the same
                # function, and effects in outer wrappers, still matter.
                initialized = {
                    tuple(norm(spell(a)) for a in args[:2])
                    for name, args in f.calls
                    if name == "pio_sm_init" and len(args) == 4
                }
                targets = programs_of(f)
                if initialized and self.p.name in targets and self.options.get("init"):
                    continue
                called = {id(name) for name, _ in f.calls}
                for ts in statements_in(f.body):
                    if writes_register(ts):
                        # An offset label exported by a different program,
                        # used in that program's patch helper, identifies
                        # the instruction image independently of SM names.
                        other_patch = (
                            f.owner != self.p.name
                            and f.owner in self.index.labels
                            and f.name.startswith(f.owner + "_")
                            and len(ts) >= 6
                            and ts[1:5] == ["->", "instr_mem", "[", "="]
                            and len(ts[3].children) == 3
                            and NAME.fullmatch(ts[3].children[0])
                            and ts[3].children[1] == "+"
                            and ts[3].children[2] in self.index.labels[f.owner]
                            and not writes_register(ts[5:])
                        )
                        if not other_patch:
                            self.error(ts[0].loc, "Direct PIO register write in " + f.name)
                    for token in flatten(ts):
                        if sdk_effect(token) and id(token) not in called:
                            self.error(token.loc, "Indirect runtime PIO operation " + token)
                        if token in self.index.macros:
                            self.error(token.loc, "Possible runtime PIO effects in macro " + token)
                for name, args in f.calls:
                    if not name.startswith(("pio_sm_set_", "pio_sm_exec")) or not possible_same(
                        self.target, args[:2]
                    ):
                        continue
                    if tuple(norm(spell(a)) for a in args[:2]) in initialized:
                        continue
                    if name.startswith("pio_sm_set_") and name != "pio_sm_set_enabled":
                        self.error(name.loc, f"Runtime SM reconfiguration by {name} in {f.name}")
                    if name.startswith("pio_sm_exec"):
                        if len(args) != 3:
                            self.error(name.loc, "Malformed runtime injection in " + f.name)
                            continue
                        if self.inherited and self.jump(args) not in (None, self.p.name):
                            continue
                        self.host_instruction(name.loc, args)
        return self


def cast(types, value):
    for typ in types:
        if typ == "float":
            return ce.single(value)
        if typ in ce.TYPES:
            return ce.Number(int(bool(value)) if typ == "bool" else int(value), *ce.TYPES[typ])
    return value


def shared_objects(index, p, overrides, params, symbols, setters, root, consumer):
    """Resolve a unique, unconditional writer of a persistent configuration.
    Never look up an unqualified local in another function. For a member
    require the same declared receiver type, as well as the same access path.
    """
    shared = {}

    def receiver(f, key):
        member = re.split(r"(?:->|\.)", key)[0]
        return next((spell(a[:-1]) for a in f.args if a and a[-1] == member), None)

    for name, args in root.calls:
        if name != "pio_sm_init" and not any(f.setup for f in index.lookup.get((name, len(args)), ())):
            continue
        for arg in args:
            key = norm(spell(arg))
            if key in shared or (
                key not in index.global_names
                and not receiver(root, key)
                and key.split(".")[0] not in root.defines
            ):
                continue
            if key not in index.global_names and "." not in key and "->" not in key:
                continue
            writers = []
            index.spend(index.size)
            for f in index.functions:
                if f == root or receiver(f, key) != receiver(root, key):
                    continue
                for ts in statements_in(f.body):
                    if "=" in ts and norm(spell(ts[: ts.index("=")])) == key:
                        writers.append(f)
            if len(writers) != 1:
                continue
            writer = writers[0]
            if not any(
                kind == "simple" and "=" in ts and norm(spell(ts[: ts.index("=")])) == key
                for kind, ts, _, _ in writer.body
            ):
                continue
            w = Reader(index, p, overrides, params, symbols, setters)
            w.writing = key
            w.run(writer)
            if key in w.shared:
                obj = w.shared[key]
                shared[key] = obj
                if obj.program == p.name:
                    consumer.errors.extend(w.errors)
                    if "sync_mask" in w.locations:
                        consumer.bypass = w.bypass
                        consumer.locations["sync_mask"] = w.locations["sync_mask"]
                consumer.offsets[obj.base] = obj.program
                consumer.assume(obj.loc, f"Use {key} prepared by {writer.name} on the same object")
    return shared


def programs_of(f):
    return {
        n.removesuffix("_program_get_default_config")
        for n in f.names
        if n.endswith("_program_get_default_config")
    }


def candidates(index, p, overrides, params, symbols, setters):
    index.reset_budget()
    functions = index.functions
    roots = []
    for f in functions:
        if "pio_sm_init" not in f.names and f.name != "<fragment>":
            continue
        if f.name == "<fragment>" and f.owner not in ("", p.name):
            continue
        targets = programs_of(f)
        if targets and p.name not in targets and p.name + "_program" not in f.names:
            continue
        if (
            not targets
            and f.owner
            and f.owner != p.name
            and not any(n.startswith(p.name + "_") for n in f.names)
        ):
            continue
        index.spend(index.size)
        callers = [
            g
            for g in functions
            if g != f
            for name, args in g.calls
            if name == f.name and f.required <= len(args) <= len(f.args)
        ]
        roots.extend((root, f) for root in callers or [f])
    if len(roots) > 48:
        raise ValueError("initializer candidate bound")
    results = []
    for root, initializer in dict.fromkeys(roots):
        r = Reader(index, p, overrides, params, symbols, setters)
        for scope in dict.fromkeys((initializer, root)):
            r.shared.update(shared_objects(index, p, overrides, params, symbols, setters, scope, r))
        r.run(root)
        r.finish(root)
        if not r.cfg and (r.unrelated or not (r.values or r.errors or r.bypass)):
            continue
        if r.cfg and not r.cfg.program and any("Unknown configuration object" in msg for _, msg in r.errors):
            if (
                root.owner is None
                and len(index.programs) > 1
                and not any(t.startswith(p.name + "_") for t in root.names)
            ):
                continue
        if not r.cfg and root.name != "<fragment>" and not r.errors:
            continue
        results.append((root, r))
    return results


def read(index, p, overrides, symbols, setters, report, issue, assign):
    """Select or reconcile candidates before considering pin allocation.

    Assignment replays the entire evaluation. In particular a parameter
    substitution must also propagate through masks and startup calls.
    """
    params = overrides.get("params", {})
    if not isinstance(params, dict) or any(
        not isinstance(k, str)
        or not k.strip()
        or re.fullmatch(r"\w+\s+\w+", k)
        or type(v) not in (int, bool, float)
        or not -(1 << 63) <= v < 1 << 64
        for k, v in params.items()
    ):
        raise ValueError("invalid params")
    if "init" in overrides and not isinstance(overrides["init"], str):
        raise ValueError("invalid init")
    ignore = overrides.get("ignore_calls", [])
    if not isinstance(ignore, list) or any(not isinstance(s, str) or not NAME.fullmatch(s) for s in ignore):
        raise ValueError("invalid ignore_calls")
    report.update(assumptions=[], candidate_inits=[], field_sources={}, host_exec=[])
    for error in index.errors:
        issue("sdk", p.line, error)
    results = candidates(index, p, overrides, params, symbols, setters)
    for root, r in results:
        f = r.init or root
        report["candidate_inits"].append(f.loc.record(name=f.name, caller=root.name))
    if "init" in overrides:
        results = [(f, r) for f, r in results if overrides["init"] in (f.name, (r.init or f).name)]
    if not results:
        explicit = overrides.keys() - {"params", "ignore_calls", "init"}
        if (
            "init" in overrides
            or index.host
            and (not explicit or index.effects or index.errors)
            or any(p.name in programs_of(f) and f.setup for f in index.functions)
        ):
            issue(
                "sdk",
                p.line,
                "No matching initializer found. Resolve the setup or omit the host file for an independent profile",
            )
        return {}, [], 0, {}
    first = results[0][1]
    if any(
        {k: v for k, v in r.values.items() if k not in overrides}
        != {k: v for k, v in first.values.items() if k not in overrides}
        or [a[1:] for a in r.actions] != [a[1:] for a in first.actions]
        or (r.bypass != first.bypass and not {"sync_bypass", "sync_mask"}.intersection(overrides))
        or r.errors != first.errors
        or r.running != first.running
        for _, r in results[1:]
    ):
        issue("sdk", p.line, "Different possible initializers or call sites")
        # Keep only evidence common to every candidate, never pick a winner.
        for key, val in list(first.values.items()):
            if any(key not in r.values or r.values[key] != val for _, r in results[1:]):
                first.values.pop(key)
                first.locations.pop(key, None)
        first.actions = []
        first.running = []
        first.locations.pop("defaults", None)
        if any(r.bypass != first.bypass for _, r in results):
            first.locations.pop("sync_mask", None)
            first.bypass = 0
        for _, r in results[1:]:
            for k, v in r.unknown.items():
                first.unknown.setdefault(k, set()).update(v)
            for a in r.assumptions:
                if a not in first.assumptions:
                    first.assumptions.append(a)
    if assign:
        supplied = first.values | overrides
        for k in PIN_KEYS:
            count = supplied.get(k.replace("_base", "_count"), 1) if k in ("set_base", "out_base") else 1
            if k == "in_base":
                for word in p.words:
                    if word >> 13 == 2 and not word & 0xE0:
                        count = max(count, word & 31 or 32)
                    if word >> 13 == 1 and word & 0x60 == 0x20:
                        count = max(count, 1 + (word & 31))
                    if word >> 13 == 5 and not word & 7:
                        count = 32
            if k == "side_base" and p.meta["sideset"]:
                count = p.meta["sideset"]["size"] - p.meta["sideset"]["optional"]
            if not isinstance(count, int) or not 1 <= count <= 30:
                first.nonpin.update(first.unknown.get(k, ()))
                continue
            for key in first.unknown.get(k, ()):
                first.pin_widths[key] = max(first.pin_widths.get(key, 1), count)
            if isinstance(supplied.get(k), int):
                first.used.update(range(supplied[k], supplied[k] + count))
                first.nonpin.update(first.unknown.get(k, ()))
        first.used.update(word & 31 for word in p.words if word >> 13 == 1 and not word & 96)
        free = set(range(30)) - first.used
        extra = {}
        for _, r in results[1:]:
            first.nonpin.update(r.nonpin)
            free.difference_update(r.used)
        for k in sorted(first.pin_uses - first.nonpin):
            if not free or k in params or not re.fullmatch(r"[a-zA-Z_]\w*(?:(?:[.]|->)\w+|\[\w+\])*", k):
                continue
            width = first.pin_widths.get(k, 1)
            for pin in sorted(free):
                window = set(range(pin, pin + width))
                if window <= free:
                    extra[k] = pin
                    free -= window
                    break
        if extra:
            selected = read(
                index, p, dict(overrides, params=params | extra), symbols, setters, report, issue, False
            )
            for k, v in extra.items():
                report["assumptions"].append(dict(message=f"Assigned {k} to GPIO {v}", parameter=k, gpio=v))
            return selected
    if first.guard_uses:
        first.unknown["guard"] = first.guard_uses
    report["assumptions"] = first.assumptions
    report["field_sources"] = {k: v.record() for k, v in first.locations.items()}
    for loc, msg in first.errors:
        if index.host and overrides.keys() - {"params", "ignore_calls", "init"}:
            msg += ". Resolve this construct or omit the host file for an independent profile"
        issue("sdk", loc.line, msg)
    for loc, v, expr in first.running:
        word = int(v) if isinstance(v, int) else None
        report["host_exec"].append(loc.record(instruction=expr, word=word))
    return first.values, first.actions, first.bypass, first.unknown
