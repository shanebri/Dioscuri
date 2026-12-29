; ADAT receive sampler (engine 0): NRZI line on ui[6] to bits on the engine link.
; SHIFTCTRL=0x08 (shift left, autopush at 32), PINCTRL=0 (JMP pin ui[6]),
; wrap 22..25 (EXECCTRL=0x0336). 4 clocks a bit.
; An edge is a one. Every further 4 clocks without one is a zero: after an edge
; seen at clock p, zeros are written at p+6, p+10, ... so the next edge may come
; a clock early or late. Timing restarts at every edge.
    mov y, ~null            ; source of ones
    jmp low_zero
high:                       ; after a rise, at p+1
    in y, 1
    jmp pin, high_b         ; a fall is seen by falling through
    jmp low
high_b:
    jmp pin, high_c
    jmp low
high_c:
    jmp pin, high_d
    jmp low
high_d:
    jmp pin, high_zero
    jmp low
high_zero:
    in null, 1              ; p+6, p+10, ...
    jmp pin, high_e
    jmp low
high_e:
    jmp pin, high_f
    jmp low
high_f:
    jmp pin, high_zero
    jmp low
low:                        ; after a fall, at p+2
    in y, 1
    jmp pin, high
    jmp pin, high
    jmp pin, high
low_zero:
    in null, 1
    jmp pin, high
    jmp pin, high
    jmp pin, high           ; wrap top: back to low_zero at no cost
