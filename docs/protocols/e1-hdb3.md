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

## Results

| Program | Words | Runs on 0x21 | Engine |
| --- | ---: | --- | --- |
| [e1_encode](../../examples/e1_encode.asm) | 32 | Yes | Transmit, engine 0 |
| [e1_drive](../../examples/e1_drive.asm) | 2 | Yes | Transmit, engine 1 |
| [e1_sample](../../examples/e1_sample.asm) | 12 | Yes | Receive, engine 0 |
| [e1_decode](../../examples/e1_decode.asm) | 61 | No, needs 64-word IMEM | Receive, engine 1 |

Both directions also need the engine link. All run at 2.048 Mbit/s with a 49.152 MHz clock.

| Level | E1 tests | Evidence |
| --- | --- | --- |
| Reference model against RTL | Every clock of every test | `test/test_e1.py` `Bench.tick` |
| RTL, 64-word IMEM and engine link | 8 of 8 | `python test/run.py --imem64 --engine-link` |
| Exact gate netlist `fe6faacc` | 8 of 8 | Functional simulation, no back-annotated delays |
| FPGA board or real line | Not run | |

The reference model had no engine link. It was added to `tools/pio_reference.py` for these tests.
There is no concurrency case, because each direction uses both engines.

### Receive margins

Sweep of `e1_sample` in the reference model, 12 random streams of 1,500 bits per point.
Jitter is uniform and independent on each edge, not sinusoidal.

| Sweep | All 12 streams correct | First point with errors |
| --- | --- | --- |
| Pulse width, no jitter | 40 to 360 ns | None found |
| Edge jitter, peak to peak | Up to 120 ns (0.25 UI) | 140 ns |
| Rate error with 98 ns jitter | -0.1% to +1% | -0.5% and +2% |

The rate requirement is +/-50 ppm (0.005%).

### What the chip lacks for E1

- No CRC hardware, so CRC-4 multiframing is left to the host.
- No XOR or compare against a constant, so the chip cannot search for frame alignment.
  The host finds the frame alignment word in the received bit stream.
- Line coding uses both engines, so E1 is one direction at a time.
- `e1_decode` uses 61 of 64 words.

## Using it

[tools/e1.py](../../tools/e1.py) builds frames and FIFO words. Set the registers as each source
file's header states, set `LINK_MODE` (selector `0x1F`) to 1 with both engines stopped, and
start both engines with one group START.

- Reset leaves `uo[0]` high. For transmit, give engine 1 ownership of `uo[1:0]`, write its
  `PINS` to 0, then enable the line driver.
- The host must average one 32-bit word every 15.6 us.
- The transmitter holds its last 15 or fewer symbols, and up to three zeros, until more data
  arrives. A real line never stops, so keep sending.
- Received bit 31 of the first word is the first mark seen. Bytes are not aligned to the frame.
- IRQ0 on engine 1 is a code violation and IRQ1 is loss of signal. If the host stops reading,
  the sampler drops symbols and sets DEBUG2 on engine 0.
