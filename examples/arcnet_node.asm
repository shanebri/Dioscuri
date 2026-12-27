; ARCNET (ATA 878.1) token station in one engine, 50 MHz. Needs 64-word IMEM.
; It takes tokens addressed to it, waits TTA, sends any queued broadcast, and
; passes the token to its successor without host help. IRQ0 is set per token taken.
;
; First FIFO word C = (~ID << 24) | (~ID << 16) | (0xFB << 8) | NEXT, one byte each.
; ENTRY=5 also creates the first token. ENTRY=30 waits for one.
; Queue a broadcast as one word per byte: byte | 3 << 8, and byte | 13 << 8 for
; the last. Follow it with 0x004, which sends the token.
; DIVIDER=1, SHIFTCTRL=0x83 (right shifts, pull threshold 8, no autopull),
; wrap 1..60, SET base=nPULSE1 width=2, IN base = JMP pin = receive input.
;
; The upper byte of an outgoing word is the address to continue at after its eight bits. In C the
; bits after NEXT are 0xFB, so sending NEXT continues at 59. Addresses 0, 3, 13, 59, 60 are fixed.
; Receiving: OSR=C. Transmitting: ISR=C. A token shifts into ISR as exactly C.
token_sent_fid:             ; 0
    set y, 1 [1]
send_next:                  ; 1, wrap target
    mov osr, isr
    jmp isu
packet_byte:                ; 3
    pull block
    jmp isu [2]
launch:                     ; 5
    pull block
    mov isr, osr
have_token:                 ; 7: TTA
    set x, 18
wait_gap:
    jmp x--, wait_gap [31]
    set x, 4                ; an empty FIFO makes PULL take X: the ITT FID
    pull noblock
    set x, 7                ; SD plus prefix marks
    jmp mark
packet_end:                 ; 13: TBR
    set x, 24
    jmp wait_gap
isu:
    set x, 1 [2]
mark:
    set pins, 2 [4]
    set pins, 1 [4]
    set pins, 3 [8]
    jmp x--, mark
    nop [17]
bit:
    out x, 1
    jmp !x, zero
    set pins, 2 [4]
    set pins, 1 [4]
join:
    set pins, 3
    jmp !osre, again
    out pc, 6
again:
    jmp bit [5]
zero:
    jmp join [9]
attach:                     ; 30
    pull block
    mov isr, osr
listen:                     ; 32
    mov osr, isr
idle:                       ; 288 clocks high, with NEXT seeding ISR for the comparison
    in osr, 8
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
    wait 0, pin, 0 [21]
delimiter:
    jmp pin, idle
    jmp x--, delimiter [18]
    set x, 2
byte:
    jmp pin, idle [10]
    wait 0, pin, 0 [19]
    set y, 7 [1]
    jmp pin, good [19]
    jmp idle
good:
    in pins, 1 [18]
    jmp y--, good
    jmp x--, byte
    jmp pin, compare        ; nothing may follow the third ISU
    jmp idle
compare:
    mov x, isr
    mov y, osr
    jmp x!=y, idle
    jmp taken
next_sent:                  ; 59: NEXT is sent twice
    jmp !y, listen
    set y, 0                ; 60, wraps to send_next
taken:
    irq set, 0
    set x, 7
    mov pc, x               ; have_token, in the other page
