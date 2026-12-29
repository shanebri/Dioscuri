"""One RP2040 PIO state machine, following RP2040 datasheet chapter 3.

tick() is one enabled SM cycle. The caller supplies already synchronized GPIO
samples and services queues/flags *between* ticks. PC and branch operands in
memory are absolute, as on the chip. Injected instructions are never relocated.
"""

from collections import deque

MASK = (1 << 32) - 1


class StateMachine:
    def __init__(
        self,
        words,
        *,
        origin=0,
        entry=0,
        wrap_target=0,
        wrap=None,
        side_count=0,
        optional=False,
        side_pindirs=False,
        side_base=0,
        out_base=0,
        out_count=0,
        set_base=0,
        set_count=5,
        in_base=0,
        jmp_pin=0,
        in_right=True,
        out_right=True,
        autopush=False,
        autopull=False,
        push_threshold=32,
        pull_threshold=32,
        fifo_join="none",
        sm=0,
        pins=0,
        directions=0,
        status_rx=False,
        status_threshold=0,
    ):
        if not 0 <= origin < origin + len(words) <= 32:
            raise ValueError("program outside RP2040 memory")
        self.memory = dict(enumerate(words, origin))
        self.pc = origin + entry
        self.first = origin + wrap_target
        self.last = origin + (len(words) - 1 if wrap is None else wrap)
        self.side_count, self.optional = side_count, optional
        self.side_pindirs, self.side_base = side_pindirs, side_base
        self.out_group, self.set_group = (out_base, out_count), (set_base, set_count)
        self.in_base, self.jmp_pin = in_base, jmp_pin
        self.in_right, self.out_right = in_right, out_right
        self.autopush, self.autopull = autopush, autopull
        self.push_threshold, self.pull_threshold = push_threshold or 32, pull_threshold or 32
        self.tx_depth, self.rx_depth = {"tx": (8, 0), "rx": (0, 8), "none": (4, 4)}[fifo_join]
        self.sm, self.pins, self.directions = sm, pins, directions
        self.status_rx, self.status_threshold = status_rx, status_threshold
        self.x = self.y = self.isr = self.osr = self.irq = self.delay = 0
        self.shifted_in, self.shifted_out = 0, 32
        self.tx, self.rx = deque(), deque()
        self.injected = self.ack = None
        self.popped = self.pushed = self.retired = None
        self.stall = self.refilled_from = None

    def _flag(self, operand):
        index = operand & 7
        if operand & 16:
            index = (index & 4) | ((index + self.sm) % 4)
        return 1 << index

    def _write_gpio(self, group, value, direction):
        base, width = group
        state = self.directions if direction else self.pins
        for i in range(width):
            bit = 1 << ((base + i) % 32)
            state = state | bit if value & (1 << i) else state & ~bit
        if direction:
            self.directions = state
        else:
            self.pins = state

    def _read(self, source):
        if source == 0:
            return ((self.gpio | (self.gpio << 32)) >> self.in_base) & MASK
        if source == 5:
            queue = self.rx if self.status_rx else self.tx
            return MASK if len(queue) < self.status_threshold else 0
        return {1: self.x, 2: self.y, 3: 0, 6: self.isr, 7: self.osr}[source]

    def _load(self, dest, data, *, out_bits=None, immediate=False):
        if dest == 0 or dest == 4 and (immediate or out_bits is not None):
            self._write_gpio(self.set_group if immediate else self.out_group, data, dest == 4)
        elif dest == 1:
            self.x = data
        elif dest == 2:
            self.y = data
        elif dest == 5:
            self.resume = data % 32
        elif dest == 6:
            self.isr = data
            self.shifted_in = out_bits or 0
        elif dest == 7 and out_bits is None:
            self.osr, self.shifted_out = data, 0
        elif dest in (4, 7):
            self.child = data & 0xFFFF
        elif dest != 3 or out_bits is None:
            raise ValueError("reserved destination")

    def _pull(self):
        if self.tx:
            self.popped = self.tx.popleft()
            self.osr = self.popped
        else:
            self.osr = self.x
        self.shifted_out = 0

    def _push(self, data):
        if len(self.rx) < self.rx_depth:
            self.rx.append(data)
            self.pushed = data
        self.isr = self.shifted_in = 0

    def _refill(self):
        if self.autopull and self.shifted_out >= self.pull_threshold and self.tx:
            self.refilled_from = (self.osr, self.shifted_out)
            self._pull()

    def _branch(self, condition, address):
        take = True
        if condition == 1:
            take = self.x == 0
        elif condition == 2:
            take = self.x != 0
            self.x = (self.x - 1) & MASK
        elif condition == 3:
            take = self.y == 0
        elif condition == 4:
            take = self.y != 0
            self.y = (self.y - 1) & MASK
        elif condition == 5:
            take = self.x != self.y
        elif condition == 6:
            take = self.gpio & (1 << self.jmp_pin)
        elif condition == 7:
            take = self.shifted_out < self.pull_threshold
        if take:
            self.resume = address

    def _execute(self, word):
        """Return False to retry this instruction. Side-set is independent."""
        opcode = word & 0xE000
        field = (word >> 5) % 8
        n = word % 32
        width = n or 32
        if opcode == 0:
            self._branch(field, n)
        elif opcode == 0x2000:
            source = field % 4
            high = field >= 4
            if source == 2 and not n & 8:
                flag = self._flag(n)
                if bool(self.irq & flag) != high:
                    self.stall = "wait_irq"
                    return False
                if high:
                    self.irq &= ~flag
            elif source in (0, 1):
                pin = (n + (self.in_base if source else 0)) % 32
                if bool(self.gpio & (1 << pin)) != high:
                    self.stall = "gpio"
                    return False
            else:
                raise ValueError("reserved WAIT")
        elif opcode == 0x4000:
            if field in (4, 5):
                raise ValueError("reserved IN")
            data = self._read(field) % (1 << width)
            count = min(32, self.shifted_in + width)
            if self.in_right:
                result = (data << (32 - width)) | (self.isr >> width)
            else:
                result = ((self.isr << width) | data) & MASK
            if self.autopush and count >= self.push_threshold:
                if len(self.rx) >= self.rx_depth:
                    self.stall = "autopush"
                    return False
                self._push(result)
            else:
                self.isr, self.shifted_in = result, count
        elif opcode == 0x6000:
            # §3.5.4.2: an initially empty OSR cannot be filled and
            # shifted on one cycle. A just-emptied OSR *can* be refilled.
            if self.autopull and self.shifted_out >= self.pull_threshold:
                self.stall = "autopull"
                return False
            if self.out_right:
                self.osr, data = divmod(self.osr, 1 << width)
            else:
                data, self.osr = divmod(self.osr << width, 1 << 32)
            self.shifted_out = min(32, self.shifted_out + width)
            self._load(field, data, out_bits=width)
        elif opcode == 0x8000:
            if n:
                raise ValueError("reserved FIFO operation")
            conditional, blocking = word & 64, word & 32
            if word & 128:
                if (conditional or self.autopull) and self.shifted_out < self.pull_threshold:
                    return True
                if blocking and not self.tx:
                    self.stall = "pull"
                    return False
                self._pull()
            elif not conditional or self.shifted_in >= self.push_threshold:
                if blocking and len(self.rx) >= self.rx_depth:
                    self.stall = "push"
                    return False
                self._push(self.isr)
        elif opcode == 0xA000:
            if field == 3 or n >= 24 or n % 8 == 4:
                raise ValueError("reserved MOV")
            data = self._read(n % 8)
            if n & 8:
                data ^= MASK
            elif n & 16:
                data = int(format(data, "032b")[::-1], 2)
            self._load(field, data)
        elif opcode == 0xC000:
            if field > 3 or n & 8:
                raise ValueError("reserved IRQ")
            bit = self._flag(n)
            if word & 64:  # CLEAR takes priority over WAIT (section 3.4.9).
                self.irq &= ~bit
            elif field == 0:
                self.irq |= bit
            elif self.ack is None:
                self.irq |= bit
                self.ack = bit
                self.stall = "irq_ack"
                return False
            elif self.irq & self.ack:
                self.stall = "irq_ack"
                return False
            else:
                self.ack = None
        else:
            if field not in (0, 1, 2, 4):
                raise ValueError("reserved SET")
            self._load(field, n, immediate=True)
        return True

    def exec(self, word):
        """Issue a raw SM_INSTR write. tick() attempts it, retaining it on stall."""
        if self.injected is not None or self.delay or not 0 <= word <= 65535:
            raise ValueError("busy SM or invalid instruction")
        self.injected = word

    def tick(self, gpio=0):
        self.popped = self.pushed = self.retired = None
        self.stall = self.refilled_from = None
        if self.delay:
            self.delay -= 1
            self._refill()
            return
        self.gpio = gpio & MASK
        self.child = None
        if self.injected is None:
            word = self.memory[self.pc]
            self.resume = self.first if self.pc == self.last else (self.pc + 1) % 32
        else:
            word = self.injected
            self.resume = self.pc
        finished = self._execute(word)
        self._refill()
        delay_bits = 5 - self.side_count - self.optional
        if self.side_count and (not self.optional or word & 0x1000):
            self._write_gpio((self.side_base, self.side_count), word >> (8 + delay_bits), self.side_pindirs)
        if finished:
            if self.injected is None:
                self.retired = self.pc
            self.pc, self.injected = self.resume, self.child
            if self.child is None:
                self.delay = (word >> 8) % (1 << delay_bits)
