; ADAT line driver (engine 1): NRZI, one bit every 4 clocks, on uo[0].
; SHIFTCTRL=0x04 (shift left, autopull at 32), PINCTRL=0x0008 (OUT uo[0]),
; wrap 0..3 (EXECCTRL=0x0060). Y is the line level. An empty link holds it.
bit:
    out x, 1
    jmp !x, keep
    mov y, ~y
    mov pins, y             ; wrap top: back to bit
keep:
    jmp bit [1]             ; so that a zero also takes 4 clocks
