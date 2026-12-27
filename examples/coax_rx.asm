; IBM 3270 coax frame receiver, 2.3587 Mbit/s: 20 clocks per bit at 47.1748 MHz.
; ui[6] receive, idle low. SHIFTCTRL=0, PINCTRL=0, wrap 0..29 (EXECCTRL=0x03A0).
; RX FIFO: one word per 3270 word (bits 10..1 data, bit 0 parity), then 0xFFFFFFFF.
; IRQ1 is set before the end word if a bit had no transition. A full FIFO drops
; words and sets DEBUG2. Timing restarts at the middle of every bit.
hunt:
    wait 0 pin 0
    wait 1 pin 0
    set x, 11
high:                       ; only the start violation stays high for 24 clocks
    jmp pin, still
    jmp hunt
still:
    jmp x--, high
    wait 0 pin 0            ; first half of the sync bit
sync:
    wait 1 pin 0            ; its middle
    set y, 10 [12]
next:                       ; 3/4 of a bit later: the first half of the next bit
    jmp pin, falls
    set x, 8                ; low, so the next bit is 1
rise:
    jmp pin, got
    jmp x--, rise
    jmp bad
falls:
    set x, 8                ; high, so the next bit is 0
fall:
    jmp pin, wait_fall      ; falls straight into got, as quickly as a rise gets there
got:
    in pins, 1              ; the level after the middle edge is the bit
    jmp y--, next [11]
    jmp pin, end            ; after parity: a 0 here starts the ending sequence
    push noblock
    jmp sync
wait_fall:
    jmp x--, fall
    jmp bad
end:
    push noblock
    set x, 3                ; let the two high bits pass
tail:
    jmp x--, tail [15]
    jmp done
bad:
    irq set, 1
done:
    mov isr, ~null
    push noblock
