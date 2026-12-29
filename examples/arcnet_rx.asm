; ARCNET (ATA 878.1) frame receiver, 2.5 Mbit/s, 20 clocks per symbol at 50 MHz.
; RX FIFO: one word per byte (FID first, zero extended), then 0xFFFFFFFF at frame end.
; IRQ1 is set before the end word if the frame was malformed. A full FIFO drops
; words and sets DEBUG2; it never disturbs the timing.
; DIVIDER=1, SHIFTCTRL=3, EXECCTRL=0x03e0, IN base = JMP pin = receive input (low = pulse).
; Each ISU is timed from the falling edge of its second prefix mark.
idle:                       ; 288 clocks high: longer than any gap inside a frame
    set y, 2
idle_outer:
    set x, 31
idle_poll:
    jmp pin, idle_high
    jmp idle
idle_high:
    jmp x--, idle_poll [1]
    jmp y--, idle_outer
    set x, 4
    wait 0, pin, 0 [22]     ; first SD mark
delimiter:                  ; marks 2 to 6, sampled 3 clocks into each symbol
    jmp pin, idle
    jmp x--, delimiter [18]
byte:                       ; first prefix mark, or the end of the frame
    jmp pin, eof
    set y, 7 [10]
    wait 0, pin, 0 [22]     ; second prefix mark
    jmp pin, good [19]      ; prefix zero
    jmp bad
good:
    in pins, 1
    jmp !y, last
    jmp y--, good [17]
last:
    mov isr, ~isr
    in null, 24
    push noblock [14]
    jmp byte
eof:                        ; nine zeros must follow the last ISU
    set y, 1
eof_outer:
    set x, 22
eof_poll:
    jmp pin, eof_high
    jmp bad
eof_high:
    jmp x--, eof_poll [2]
    jmp y--, eof_outer
    jmp finish
bad:
    irq set, 1
finish:
    mov isr, ~null
    push noblock            ; wraps to idle
