; IBM 3270 coax frame transmitter, 2.3587 Mbit/s: 20 clocks per bit at 47.1748 MHz.
; uo[0] data, uo[1] transmit enable. SHIFTCTRL=0 (shift left, no autopull),
; PINCTRL=0x1008 (OUT uo[0], SET uo[1:0]), wrap 0..24 (EXECCTRL=0x0300). PINS=0 first.
; TX FIFO, one word per 3270 word, from bit 31: ten data bits, parity, then 1 if
; another word follows or 0 to end the frame. An empty FIFO inside a frame
; stretches the line and spoils it.
    pull block              ; first word of a frame
    set y, 4
quiesce:                    ; five ones
    set pins, 2 [9]
    set pins, 3 [8]
    jmp y--, quiesce
    set pins, 2 [29]        ; violation: 1.5 bits low,
    set pins, 3 [29]        ; 1.5 bits high
sync:
    set pins, 2 [9]         ; sync bit, always 1
    set pins, 3 [7]
    out x, 1
    set y, 10
bit:                        ; X is the bit, inverted for the first half
    mov pins, ~x [9]
    mov pins, x [4]
    out x, 1
    jmp y--, again
    jmp !x, end             ; X is now the "another word follows" flag
    pull block
    jmp sync
again:
    jmp bit [2]
end:
    nop [1]                 ; finish the parity bit
    set pins, 3 [9]         ; a zero,
    set pins, 2 [9]
    set pins, 3 [31]        ; then two bits high
    set pins, 3 [7]
    set pins, 0
