; IBM 3270 terminal on one engine: receives a frame and replies on the same link.
; Needs 64-word IMEM. 20 clocks per bit at 47.1748 MHz.
; ui[6] receive, uo[0] data, uo[1] transmit enable. SHIFTCTRL=0, PINCTRL=0x1008,
; ENTRY=0, wrap 0..63 (EXECCTRL=0x203E0). Write PINS=0 first.
; RX FIFO: the words of each frame (bits 10..1 data, bit 0 parity). IRQ0 marks the
; end of a frame, IRQ1 a frame abandoned for lack of a transition.
; TX FIFO: reply words as for coax_tx.asm. A POLL takes a queued reply if there is
; one and otherwise sends TT/AR. Any other command waits for the host's reply.
; Page 0 receives and falls through into page 1, which replies and wraps.
hunt:
    wait 0 pin 0
    wait 1 pin 0
    set x, 11
high:
    jmp pin, still
    jmp hunt
still:
    jmp x--, high
    wait 0 pin 0
sync:
    wait 1 pin 0
    set y, 10 [12]
next:
    jmp pin, falls
    set x, 8
rise:
    jmp pin, got
    jmp x--, rise
    jmp bad
falls:
    set x, 8
fall:
    jmp pin, wait_fall
got:
    in pins, 1
    jmp y--, next [11]
    jmp pin, end
    push noblock
    jmp sync
wait_fall:
    jmp x--, fall
    jmp bad
bad:
    irq set, 1
    jmp hunt
end:
    mov x, isr              ; keep the last word of the frame
    push noblock
    set y, 5                ; the ending sequence, then about 1 us of turnaround
tail:
    jmp y--, tail [15]
    nop
    nop
    irq set, 0
; address 32
    set y, 11               ; a POLL word with its parity
    jmp x!=y, other         ; only commands end in 01, so the last word is enough
    in y, 1                 ; build TT/AR: all zero data, parity 1
    in null, 21
    mov x, isr
    pull noblock            ; a queued reply, else TT/AR
    jmp send
other:
    pull block
send:
    set y, 4
quiesce:
    set pins, 2 [9]
    set pins, 3 [8]
    jmp y--, quiesce
    set pins, 2 [29]
    set pins, 3 [29]
sync_out:
    set pins, 2 [9]
    set pins, 3 [7]
    out x, 1
    set y, 10
bit:
    mov pins, ~x [9]
    mov pins, x [4]
    out x, 1
    jmp y--, again
    jmp !x, done
    pull block
    jmp sync_out
again:
    jmp bit [2]
done:
    nop [1]
    set pins, 3 [9]
    set pins, 2 [9]
    set pins, 3 [31]
    set pins, 3 [7]
    set pins, 0
