"""Host helpers for the IBM 3270 coax firmware, and a line codec written from the frame
format, independently of the firmware. A line is a list of half-bit levels."""

POLL = 0x005                    # command 1, in bits 9..2, then 01
TTAR = 0x000
END = 0xffffffff                # coax_rx end-of-frame word
BAD_IRQ = 2                     # IRQ1
FRAME_IRQ = 1                   # coax_terminal IRQ0

TX_PINCTRL, TX_EXEC, RX_EXEC, TERMINAL_EXEC = 0x1008, 0x0300, 0x03a0, 0x203e0

QUIESCE = [0, 1] * 5
VIOLATION = [0, 0, 0, 1, 1, 1]
ENDING = [1, 0, 1, 1, 1, 1]


def parity(data):
    """Even parity over the sync bit and ten data bits."""
    return (1 + bin(data).count("1")) & 1


def command(code):
    return (code << 2 | 1) & 0x3ff


def data_word(byte):
    """A data byte with the odd parity bit that later devices fill in."""
    return byte << 2 | (1 ^ bin(byte).count("1") & 1) << 1


def received(data):
    """The RX FIFO word for one data word."""
    return data << 1 | parity(data)


def transmit_words(words):
    return [data << 22 | parity(data) << 21 | (index + 1 < len(words)) << 20
            for index, data in enumerate(words)]


def half_bits(bits):
    return [level for bit in bits for level in ((0, 1) if bit else (1, 0))]


def frame(words):
    """Half-bit levels of one frame."""
    bits = []
    for data in words:
        assert 0 <= data < 1024
        bits += [1] + [(data >> place) & 1 for place in range(9, -1, -1)] + [parity(data)]
    return QUIESCE + VIOLATION + half_bits(bits) + ENDING
