; E1 HDB3 encoder (engine 0). Data bits in, 2-bit line symbols out on the engine link:
; 0 = zero, 1 = positive pulse, 2 = negative pulse. See docs/protocols/e1-hdb3.md.
; TX FIFO: data, most significant bit first. SHIFTCTRL=0x0E (OUT left, IN right,
; autopull and autopush at 32), ENTRY=0, wrap 1..31 (EXECCTRL=0x03E1).
; Y holds the last pulse polarity, X the current bit. The parity of marks since the
; last violation is which half of the program is running. A zero is not sent until
; it is known whether four of them follow. Every IN is 2 bits wide, so a word fills
; to exactly 32 bits.
    set y, 2                ; inverted before every mark, so the first is positive
even:                       ; an even number of marks since the last violation
    out x, 1
    jmp x--, e0
    out x, 1
    jmp x--, e1
    out x, 1
    jmp x--, e2
    out x, 1
    jmp x--, e3
    mov y, ~y               ; four zeros: B00V, and B alternates
    in y, 2
    mov y, ~y               ; inverted again at o0, so V repeats B
    jmp o2
e3:
    in null, 2
e2:
    in null, 2
e1:
    in null, 2
e0:
    mov y, ~y
    in y, 2                 ; falls through: now an odd number
odd:
    out x, 1
    jmp x--, o0
    out x, 1
    jmp x--, o1
    out x, 1
    jmp x--, o2
    out x, 1
    jmp x--, o3
    mov y, ~y               ; four zeros: 000V. Inverted twice, so V repeats the last mark
o3:
    in null, 2
o2:
    in null, 2
o1:
    in null, 2
o0:
    mov y, ~y
    in y, 2                 ; wraps to even
