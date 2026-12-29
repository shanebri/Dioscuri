; ARCNET (ATA 878.1) frame transmitter, 2.5 Mbit/s, 20 clocks per symbol at 50 MHz.
; TX FIFO: byte count - 1, then the frame bytes from FID on, packed little endian.
; The starting delimiter, the 1-1-0 ISU prefix and the dipulses are made here.
; DIVIDER=1, SHIFTCTRL=7 (right shifts, autopull at 32), SET base=nPULSE1, width=2.
; Write PINS so both pulses are high before START. IRQ0 marks the end of a frame.
; X: mark count, then the current bit. Y: bit count. ISR: bytes left.
frame:
    pull block
    mov isr, osr
    out null, 32
    set x, 7                ; six SD ones plus the first prefix's two
mark:
    set pins, 2 [4]
pulse2:
    set pins, 1 [4]
    set pins, 3 [8]
    jmp x--, mark
    set y, 7 [17]           ; prefix zero
bit:
    out x, 1
    jmp !x, zero
    set pins, 2 [4]
    set pins, 1 [4]
join:
    set pins, 3 [6]
    jmp y--, bit
    mov y, isr
    jmp y--, next
    irq set, 0
    jmp frame
next:                       ; first prefix mark, sharing its 5 clocks with bookkeeping
    set pins, 2 [1]
    mov isr, y
    set x, 1
    jmp pulse2
zero:
    jmp join [9]
