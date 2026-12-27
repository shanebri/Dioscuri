"""Host-side helpers for the E1 firmware, and an HDB3 codec written from the line-code
definition, independently of the firmware. Symbols: 0 zero, +1 positive, -1 negative."""

FAS = 0b0011011             # timeslot 0, bits 2..8 of every other frame
FRAME_BYTES = 32


def bits_of(data):
    return [(byte >> (7 - index)) & 1 for byte in data for index in range(8)]


def words(data):
    """Frame bytes to TX FIFO words, first byte sent first."""
    assert len(data) % 4 == 0
    return [int.from_bytes(data[index:index + 4], "big") for index in range(0, len(data), 4)]


def unwords(values):
    return b"".join(value.to_bytes(4, "big") for value in values)


def frames(payloads, *, alarm=False):
    """G.704 basic frames: 30 or 31 channel bytes each, TS0 alternating FAS and non-FAS."""
    result = bytearray()
    for number, payload in enumerate(payloads):
        assert len(payload) == FRAME_BYTES - 1
        first = 0x80 | (FAS if number % 2 == 0 else 0x40 | (0x20 if alarm else 0) | 0x1f)
        result += bytes([first]) + bytes(payload)
    return bytes(result)


def encode(bits, *, polarity=-1):
    """HDB3. Every group of four zeros is replaced by 000V, or B00V when an even number
    of pulses has been sent since the last violation."""
    result, pulses, index = [], 0, 0
    while index < len(bits):
        if bits[index:index + 4] == [0, 0, 0, 0]:
            if pulses % 2:
                result += [0, 0, 0, polarity]
            else:
                polarity = -polarity
                result += [polarity, 0, 0, polarity]
            pulses, index = 0, index + 4
            continue
        if bits[index]:
            polarity = -polarity
            pulses += 1
            result.append(polarity)
        else:
            result.append(0)
        index += 1
    return result


def decode(symbols):
    """Inverse of encode for a legal stream."""
    bits, last = [], 0
    for index, symbol in enumerate(symbols):
        if symbol and symbol == last:           # violation: the whole group is zeros
            bits.append(0)
            bits[index - 3] = 0
        else:
            bits.append(1 if symbol else 0)
        last = symbol or last
    return bits
