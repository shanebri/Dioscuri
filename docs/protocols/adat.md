# ADAT optical audio on revision 0x22

Status: specification, written before the firmware. Results are added below the
pass criteria once they exist.

ADAT (Lightpipe) carries eight channels of 24-bit audio at 48 kHz over one optical
fibre, 12.288 Mbit/s. It was not a target when the chip was designed, and the
qualified ASIC is not changed for it.

Sources: [ADAT Lightpipe](https://en.wikipedia.org/wiki/ADAT_Lightpipe) (frame, coding,
rates), [XMOS lib_adat](https://www.xmos.com/documentation/XM-015136-UG/html/doc/rst/lib_adat.html)
(word layout). The original Alesis specification is not public.

## Signalling

| Item | Requirement | Clocks at 49.152 MHz |
| --- | --- | ---: |
| Bit | 81.4 ns, 12.288 Mbit/s | 4 |
| Coding | NRZI: a `1` changes the level, a `0` keeps it | |
| Frame | 256 bits, 48,000 a second | 1024 |
| Sync | Ten `0` bits and a `1` | 44 |
| User bits | Four bits and a `1` | 20 |
| Channel | Six groups of four bits, most significant first, each followed by a `1` | 120 |

Eight channels follow the user bits. The `1` after every group means the line never
stays still for more than ten bit times. At 44.1 kHz the same firmware needs a
45.1584 MHz clock. Both clocks are below the qualified 50 MHz.

## Roles and programs

| Direction | Engine 0 | Engine 1 |
| --- | --- | --- |
| Transmit | `adat_frame.asm`: samples to framed bits | `adat_line.asm`: NRZI at 4 clocks a bit |
| Receive | `adat_sample.asm`: line edges to bits | `adat_deframe.asm`: finds sync, returns samples |

Engine 0 hands bits to engine 1 over the engine link, 32 to a word.

Pins: `uo[0]` transmit, `ui[6]` receive. A real link needs an optical transmitter and
receiver module (TOSLINK), which takes and gives logic levels.

## Pass criteria

All checks use package pins only.

1. Transmit: every clock of the line matches an independently written encoder over
   several frames with no gap, for random samples, all zeros and all ones.
2. Receive: the user bits and samples equal the sent ones at every sub-clock phase,
   with a rate error of +/-100 ppm and edge jitter of +/-8 ns (a tenth of a bit).
3. Receive recovers by itself after the line stops and starts again.
4. Round trip: what the chip transmits, fed back into its receiver, gives the same
   samples.
5. The Python reference model and RTL agree on every clock, the existing suites still
   pass, and the same tests pass on the exact frozen gate netlist.

## Known limits, stated in advance

- One direction at a time. Each direction uses both engines.
- Four clocks a bit leaves little room for jitter. The limit will be measured.
- The clock sets the sample rate. There is no sample clock recovery for the audio side.
- Tests use digital signals, not an optical link or a real audio interface.
