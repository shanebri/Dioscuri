"""Host helpers for the ADAT firmware, and a frame codec written from the format,
independently of the firmware. A frame is (user bits, eight 24-bit samples)."""

FRAME_BITS = 256


def bits(frame):
    user, samples = frame
    assert 0 <= user < 16 and len(samples) == 8 and all(0 <= s < 1 << 24 for s in samples)
    result = [0] * 10 + [1] + [(user >> place) & 1 for place in range(3, -1, -1)] + [1]
    for sample in samples:
        for low in range(20, -1, -4):
            result += [(sample >> place) & 1 for place in range(low + 3, low - 1, -1)] + [1]
    assert len(result) == FRAME_BITS
    return result


def levels(stream, level=0):
    """NRZI line level for each bit."""
    result = []
    for bit in stream:
        level ^= bit
        result.append(level)
    return result


def transmit_words(frame):
    """FIFO words for adat_frame."""
    user, samples = frame
    return [user << 28] + [sample << 8 | (index == 7) for index, sample in enumerate(samples)]


def received_words(frame):
    """FIFO words from adat_deframe."""
    user, samples = frame
    return [user << 1 | 1] + [sample << 8 for sample in samples]
