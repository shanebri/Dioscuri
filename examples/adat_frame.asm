; ADAT framer (engine 0): samples in, framed bits out on the engine link.
; TX FIFO, nine words a frame: the four user bits in 31..28, then eight samples in
; 31..8 with bits 7..0 zero, except non-zero in the last channel.
; SHIFTCTRL=0x0C (shift left, autopull and autopush at 32), wrap 0..21
; (EXECCTRL=0x02A0). Every frame is 256 bits, so each starts on a word boundary.
    in null, 10             ; sync: ten zeros
    set x, 1
    in x, 1                 ; and a one
    out x, 4                ; user bits
    in x, 4
    out null, 28
    set x, 1
    in x, 1
channel:
    set y, 5                ; six groups
group:
    out x, 1                ; one bit at a time, so that autopush never drops bits
    in x, 1
    out x, 1
    in x, 1
    out x, 1
    in x, 1
    out x, 1
    in x, 1
    set x, 1
    in x, 1
    jmp y--, group
    out x, 8                ; non-zero after the last channel
    jmp !x, channel
