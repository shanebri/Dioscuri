# E1 line coding (HDB3, 2.048 Mbit/s) on revision 0x22

Status: specification, written before the firmware. Results are added below the
pass criteria once they exist.

E1 is the 2.048 Mbit/s telephone trunk. Its line code, HDB3, sends a one as a
pulse that alternates in polarity and hides every run of four zeros behind a
deliberate rule violation. It was not a target when the chip was designed, and
the qualified ASIC is not changed for it. The job splits across both engines, joined
by the hardware engine link.

Sources: [ETSI TBR 12](https://www.etsi.org/deliver/etsi_tbr/001_099/012/01_60/tbr_012e01p.pdf)
(HDB3 definition in Annex B.2, rate, pulse width),
[ITU-T G.704](https://www.itu.int/dms_pubrec/itu-t/rec/g/T-REC-G.704-199810-I!!TOC-HTM-E.htm)
frame alignment word as summarised in
[HP application note 1211-1](https://www.qsl.net/iv3cve/hp/an/pdf/an_1211-1.pdf).

## Signalling

| Item | Requirement | Clocks at 49.152 MHz |
| --- | --- | ---: |
| Bit | 488.3 ns, 2.048 Mbit/s +/-50 ppm | 24 |
| Mark | 244 ns pulse on one of two lines, then 244 ns idle | 12 + 12 |
| Zero | Both lines idle for one bit | 24 |

One engine tick is 20.345 ns. 49.152 MHz is below the qualified 50 MHz. 50 MHz itself
cannot make this rate (24.41 clocks per bit).

HDB3: marks alternate between the positive and negative line. Four zeros in a row
become `000V` if an odd number of marks has been sent since the last violation,
otherwise `B00V`. `B` obeys alternation; `V` repeats the polarity of the pulse before it.

## Roles and programs

| Direction | Engine 0 | Engine 1 |
| --- | --- | --- |
| Transmit | `e1_encode.asm`: data bits to HDB3 symbols | `e1_drive.asm`: symbols to two pulse lines |
| Receive | `e1_sample.asm`: recovers bit timing, one symbol per bit | `e1_decode.asm`: HDB3 symbols back to data bits |

Engine 0's RX FIFO feeds engine 1's TX FIFO through the engine link, 16 two-bit
symbols per word, so the host never handles a symbol. The host supplies or
collects plain data, most significant bit first, one 32-bit word every 32 bits.

Transmit pins: `uo[0]` positive pulse, `uo[1]` negative pulse, both owned by engine 1.
Receive pins: `uio[6]` positive, `uio[7]` negative, both active high, as two line
comparators would give them.

The host builds G.704 frames (32 timeslots, frame alignment word `0011011` in timeslot 0
of alternate frames). The chip sends and receives them as data.

## Pass criteria

All checks use package pins only.

1. Transmit: every clock of both lines matches an independently written HDB3 encoder for
   G.704 frames and for patterns that force every substitution case. Bits stay on the
   24-clock grid with no gap. No more than three zeros appear in a row and successive
   violations alternate in polarity.
2. Receive: the decoded bits equal the sent bits, with pulses from 10 to 15 clocks wide,
   every sub-clock phase, a rate error of +/-50 ppm, and random edge jitter of 0.2 UI peak to
   peak (98 ns; the high-frequency amplitude in TBR 12 Table 4).
3. Receive errors: two marks of one polarity that are not a substitution raise IRQ0.
   Four zeros in a row raise IRQ1. Decoding recovers after each without a restart.
4. Round trip: the pulses the chip transmits, fed back into its receiver, give the original
   bytes and the frame alignment word every 512 bits.
5. The Python reference model and RTL agree on every clock, the existing suites still
   pass, and the same tests pass on the exact frozen gate netlist.

## Known limits, stated in advance

- One direction at a time. Each direction uses both engines.
- Framing, CRC-4 and alarm bits are the host's job. The chip does not find frame alignment.
- Tests use digital pulses. A real line needs a G.703 transformer, driver and comparators.
- The clock must be 49.152 MHz.
