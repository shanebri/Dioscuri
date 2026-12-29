; E1 HDB3 decoder (engine 1). 2-bit line symbols from the engine link in, data out.
; RX FIFO: data, first bit in bit 31. SHIFTCTRL=0x0D (OUT right, IN left, autopull
; and autopush at 32), ENTRY=0, wrap 0..63 (EXECCTRL=0x203E0). Needs 64-word IMEM.
; IRQ0: two marks of one polarity that are not a substitution. IRQ1: four zeros.
; A mark is held back until it is known whether it is the B of B00V. Each symbol
; produces exactly one bit, all paths included, so byte alignment survives errors.
; After JMP X--, X is 0 for a positive mark and 1 for a negative one; Y keeps the
; held mark's polarity. IN is one bit at a time so that autopush never drops bits.
idle:                       ; 0: nothing held. Four zeros here are a loss of signal too
    set y, 3
look:
    out x, 2
    jmp x--, first
    in null, 1
    jmp y--, look
    irq set, 1
quiet:                      ; already reported: wait for a mark
    out x, 2
    jmp x--, first
    in null, 1
    jmp quiet
first:
    mov y, x
    jmp p0
m0:                         ; held mark, then a mark
    jmp x!=y, one0
    irq set, 0
one0:
    mov y, x
    set x, 1
    in x, 1
    jmp p0
m1:                         ; held mark, zero, mark
    jmp x!=y, one1
    irq set, 0
one1:
    mov y, x
    set x, 1
    in x, 1
    in null, 1
    jmp p0
    halt                    ; 25..27 are never executed: p0 must sit at 28
    halt
    halt
p0:                         ; 28: a mark is held
    out x, 2
    jmp x--, m0
    out x, 2
    jmp x--, m1             ; 31: a second zero falls through to the other page
    out x, 2                ; 32: held mark and two zeros
    jmp x--, m2
    out x, 2
    jmp x--, m3
    irq set, 1              ; the held mark, then four zeros
violation:                  ; 000V: the held mark is a one, the rest are zeros
    set x, 1
    in x, 1
bee:                        ; B00V: four zeros
    in null, 1
    in null, 1
    in null, 1
    in null, 1
    set x, 0                ; idle
    mov pc, x
m2:
    jmp x!=y, one2
    jmp bee                 ; same polarity: B00V
one2:
    mov y, x
    set x, 1
    in x, 1
    jmp zeros2
m3:
    jmp x!=y, one3
    jmp violation           ; same polarity: 000V
one3:
    mov y, x
    set x, 1
    in x, 1
    in null, 1
zeros2:
    in null, 1
    in null, 1
    set x, 28               ; p0
    mov pc, x
