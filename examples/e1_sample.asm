; E1 receive sampler (engine 0): one 2-bit symbol per bit onto the engine link.
; uio[6] = positive pulse, uio[7] = negative pulse, active high. 49.152 MHz.
; ROUTE=0x00080001 (IN base 4, so PINS reads only those two), SHIFTCTRL=0x02
; (IN right, no autopush), EXECCTRL=0x03E0.
; Bit timing restarts at every pulse. HDB3 never has more than three zeros, so the
; drift between pulses is small. Each window polls every 3 clocks from 17 to 32
; clocks after the last pulse was seen; an empty window is a zero.
; A full link drops a word and sets DEBUG2 instead of stopping the sampler.
hunt:
    mov x, pins
    jmp !x, hunt
mark:
    in x, 2 [10]
    push iffull noblock
rearm:
    set y, 5 [2]
window:
    mov x, pins
    jmp !x, miss
    jmp mark
miss:
    jmp y--, window
    in null, 2
    push iffull noblock
    jmp rearm
