; E1 line driver (engine 1): one 2-bit symbol per bit, 24 clocks, pulse for 12.
; 2.048 Mbit/s at 49.152 MHz. SHIFTCTRL=0x05 (OUT right, autopull at 32),
; PINCTRL=0x1010 (OUT and SET on uo[1:0]), wrap 0..1 (EXECCTRL=0x0020).
; uo[0] is the positive pulse, uo[1] the negative one. An empty link leaves both low.
    out pins, 2 [11]
    set pins, 0 [11]
