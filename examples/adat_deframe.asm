; ADAT deframer (engine 1): bits from the engine link to user bits and samples.
; RX FIFO, nine words a frame: (user bits << 1) | 1, then eight samples << 8.
; SHIFTCTRL=0x0C (shift left, autopull and autopush at 32), wrap 0..31
; (EXECCTRL=0x03E0).
hunt:                       ; ten zeros in a row
    set y, 9
zeros:
    out x, 1
    jmp x--, hunt
    jmp y--, zeros
one:
    out x, 1                ; then the one that ends the sync
    jmp !x, one
    set y, 3
user:
    out x, 1
    in x, 1
    jmp y--, user
    out x, 1
    jmp !x, hunt
    set x, 1
    in x, 1
    push block              ; user bits, marked by bit 0
channel:
    set y, 5
group:
    out x, 1
    in x, 1
    out x, 1
    in x, 1
    out x, 1
    in x, 1
    out x, 1
    in x, 1
    out x, 1                ; the one after the group
    jmp !x, sync            ; a zero here is the fifth zero of the next sync
    jmp y--, group
    in null, 8              ; 24 + 8 bits: pushes the sample
    jmp channel
sync:
    mov isr, null
    set y, 4                ; five zeros still to come
    jmp zeros
