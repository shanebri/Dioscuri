"""Host-side ARCNET helpers: frames, FCS, FIFO words and register settings.

See docs/protocols/arcnet.md. Frames here are the information bytes from FID on.
"""

ITT, FBE, ACK, NAK, PAC = 0x04, 0x85, 0x86, 0x15, 0x01
BROADCAST = 0
END = 0xffffffff            # arcnet_rx end-of-frame word
MALFORMED_IRQ = 2           # arcnet_rx IRQ1
LAUNCH, ATTACH = 5, 30      # arcnet_node entry points

# Continuation addresses carried above each byte sent by arcnet_node.
_MORE, _LAST, _TOKEN = 3 << 8, 13 << 8, ITT


def fcs(data):
    """CRC-16 x^16+x^15+x^2+1, initial value zero, least significant bit first."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xa001 if crc & 1 else 0)
    return crc


def token(destination):
    return bytes((ITT, destination, destination))


def enquiry(destination):
    return bytes((FBE, destination, destination))


def packet(source, destination, info, system_code=0x80):
    """Build a PAC. info is 0..252 or 256..507 bytes, excluding the system code."""
    size = len(info) + 1
    if size <= 253:
        length = bytes((256 - size,))
    elif 257 <= size <= 508:
        length = bytes((0, 512 - size))
    else:
        raise ValueError("ARCNET cannot carry 253 to 255 or more than 507 information bytes")
    body = bytes((PAC, source, destination, destination)) + length + bytes((system_code,)) + bytes(info)
    return body + fcs(body).to_bytes(2, "little")


def transmit_words(frame):
    """FIFO words for arcnet_tx."""
    padded = frame + bytes(-len(frame) % 4)
    return [len(frame) - 1] + [int.from_bytes(padded[i:i + 4], "little") for i in range(0, len(padded), 4)]


def station_word(station, successor):
    """First FIFO word for arcnet_node."""
    if not (1 <= station <= 255 and 1 <= successor <= 255):
        raise ValueError("station addresses are 1 to 255")
    inverse = station ^ 0xff
    return (inverse << 24) | (inverse << 16) | (0xfb << 8) | successor


def broadcast_words(frame):
    """FIFO words that make arcnet_node send one broadcast, then its token."""
    return [byte | _MORE for byte in frame[:-1]] + [frame[-1] | _LAST, _TOKEN]


def pin_control(transmit=0, receive=0):
    """PINCTRL for nPULSE1=uo[transmit], nPULSE2 above it, and receive input ui[6+receive]."""
    return (transmit << 8) | (2 << 11) | (receive << 16) | (receive << 20)


TX_SHIFT, RX_SHIFT, NODE_SHIFT = 0x07, 0x03, 0x83


def node_execctrl(entry):
    """Wrap 1..60 with a six-bit entry address (revision 0x22)."""
    bottom, top = 1, 60
    return (bottom | ((top & 31) << 5) | ((entry & 31) << 10) |
            ((top >> 5) << 17) | ((entry >> 5) << 18))
