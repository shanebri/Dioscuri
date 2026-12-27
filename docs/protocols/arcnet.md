# ARCNET (ATA 878.1) on revision 0x22

Status: simulated on RTL and on the exact qualified gate netlist. Not yet run on
a board or on a real ARCNET bus. Everything down to [Results](#results) was committed
before the firmware (`a905f12`).

ARCNET is a 2.5 Mbit/s token-passing network. It was not a target when the chip
was designed, and the qualified ASIC is not changed for it. Its symbol time is 400 ns, exactly 20
clocks at 50 MHz, and its 100 ns transmit pulses are exactly 5 clocks.

Source: [ATA 878.1-1999, Local Area Network: Token Bus](https://arcnet.cc/resources/ata8781.pdf),
with the P1/P2 pulse description from the
[Contemporary Controls tutorial](https://arccontrol.ccontrols.com/pdf/Tutorial.pdf).

## Signalling

| Item | Requirement | Clocks at 50 MHz |
| --- | --- | ---: |
| Symbol | 400 ns, rate tolerance 0.01% | 20 |
| Logic 1 | nPULSE1 low 100 ns, then nPULSE2 low 100 ns, then 200 ns idle | 5 + 5 + 10 |
| Logic 0 | No pulse for 400 ns | 20 |
| Starting delimiter (SD) | Six ones | 120 |
| Information symbol unit (ISU) | `1 1 0`, then eight bits, least significant first | 220 |
| Turnaround TTA | 12.0 to 13.6 us from the end of a received frame to the response | 600 to 680 |
| Broadcast delay TBR | 15.6 to 200 us from the end of a broadcast to the token pass | 780 to 10000 |
| Response timeout TRP | 74.6 to 77.6 us | 3730 to 3880 |

Idle is nPULSE1 = nPULSE2 = 1. The receiver input is active low: a dipulse
on the cable gives one low pulse.

| Frame | Contents after SD |
| --- | --- |
| ITT (token) | `04 DID DID` |
| FBE (free buffer enquiry) | `85 DID DID` |
| ACK / NAK | `86` / `15` |
| PAC (packet) | `01 SID DID DID IL SC INFO... FCS_low FCS_high` |

The FCS is CRC-16 (x^16 + x^15 + x^2 + 1), initial value zero, over the
information bytes from FID through INFO. The host computes it. The
engine has no CRC hardware.

## Roles and programs

1. `examples/arcnet_tx.asm`: sends any frame from packed FIFO bytes. SD, ISU
   prefix and dipulses are generated on chip.
2. `examples/arcnet_rx.asm`: receives any frame. It finds an idle line, checks SD
   and the ISU prefix, resynchronises on every ISU, and gives the host bytes and
   an end-of-frame marker.
3. `examples/arcnet_node.asm`: an autonomous token-ring station in one engine. It
   recognises a token addressed to it, waits TTA, optionally sends one
   host-queued broadcast, waits TBR, and passes the token to its successor. The host does
   not take part in passing the token.

Programs 1 and 2 on the two engines make one full station, with the host doing the FBE,
ACK and PAC handshake. Program 3 on both engines makes two stations on one chip.

Pins: a transmitter uses two adjacent `uo` outputs (nPULSE1, then nPULSE2). A
receiver uses `ui[6]` or `ui[7]`. DIVIDER is 1.

## Pass criteria

All checks use package pins only.

1. TX: every clock of nPULSE1/nPULSE2 matches an independently generated waveform
   for frames covering 00, FF, 55, AA and random data, including the longest
   packet (516 ISUs), with no gap between ISUs.
2. RX: the bytes and the end marker are exact for all five frame types and the longest
   packet, with 100 ns and 200 ns receive pulses, sub-clock phase offsets and a
   0.01% rate error in both directions. A bad SD gives no bytes. A missing or
   extra symbol in the ISU prefix raises the error flag, and the next good frame is received.
   A full FIFO sets the overflow flag.
3. Node: two stations exchange the token repeatedly without host accesses. Every ITT
   matches the exact waveform, and every turnaround is within TTA. A
   queued broadcast is sent once, with a valid FCS and a TBR of at least 15.6 us.
4. Node rejection: a token for another station, mismatched DIDs, another FID, an
   extra ISU, or a token pattern inside packet data must not be taken.
5. Station: FBE, ACK, PAC, ACK and token pass complete against an independent peer
   model with every response inside TRP. The peer checks the FCS.
6. The Python reference model and RTL agree, the existing suites still pass, and the
   same tests pass on the exact frozen gate netlist.

## Known limits, stated in advance

- Reconfiguration, lost-token recovery and successor search are not in the node program.
  The host must detect a silent network and restart it.
- Tests use a digital line model. A real bus needs an ARCNET transceiver, and the
  analogue levels are not covered.

## Results

| Program | Words | Runs on 0x21 | Rate |
| --- | ---: | --- | --- |
| [arcnet_tx](../../examples/arcnet_tx.asm) | 24 | Yes | 2.5 Mbit/s, exact |
| [arcnet_rx](../../examples/arcnet_rx.asm) | 32 | Yes | 2.5 Mbit/s |
| [arcnet_node](../../examples/arcnet_node.asm) | 64 | No, needs 64-word IMEM | 2.5 Mbit/s, exact |

The "Runs on 0x21" column is by program size and ISA. The tests use the 0x22 build.

| Measurement | Result | Requirement |
| --- | ---: | ---: |
| Token turnaround, two nodes sharing a line | 633 to 635 clocks (12.66 to 12.70 us) | 12.0 to 13.6 us |
| Broadcast end to token | 799 clocks (15.98 us) | 15.6 to 200 us |
| Longest packet, 516 ISUs | No gap between symbols | Continuous |

| Level | ARCNET tests | Evidence |
| --- | --- | --- |
| Reference model against RTL | Every clock of every test | `test/test_arcnet.py` `Bench.tick` |
| RTL, 64-word IMEM and engine link | 11 of 11 | `python test/run.py --imem64 --engine-link` |
| Exact gate netlist `fe6faacc` | 11 of 11 | Functional simulation, no back-annotated delays |
| FPGA board or real bus | Not run | |

### Jitter

The standard allows 50 ns of cumulative jitter within an ISU at the receiver.
Tested spacing error between any two pulses:

| Receive pulse width | arcnet_rx | arcnet_node |
| --- | ---: | ---: |
| 100 ns | 20 ns | 20 ns |
| 150 ns and 200 ns | 50 ns | 40 ns |

So `arcnet_rx` meets the 50 ns figure when the transceiver delivers pulses of at least
150 ns. `arcnet_node` stops 10 ns short of it. In a model sweep at 50 ns it missed 5 of 150
tokens. Check the pulse width of the chosen transceiver before a bus test.

### What the chip lacks for ARCNET

- No CRC hardware, so the host computes the FCS and the receiver passes it on unchecked.
- `arcnet_node` fills all 64 words. It has no room for the FBE/ACK/PAC handshake,
  so in that program data is broadcast only. Directed packets use
  `arcnet_tx` with `arcnet_rx` and a host that answers within TRP.
- `arcnet_node` checks one empty symbol after a token, where the standard asks for nine.
  `arcnet_rx` checks all nine.
- If the FIFO runs dry in the middle of a frame, the transmitter pauses and the frame is
  corrupted. Keep up with one byte every 220 clocks.

## Using it

[tools/arcnet.py](../../tools/arcnet.py) builds frames, FIFO words and register values.
Reset leaves `uo[0]` high and the other outputs low, which reads as an active pulse. Write `PINS`
with both pulse outputs high before enabling a transceiver, then set PINCTRL, SHIFTCTRL and
EXECCTRL as each source file's header states.

For a two-node ring, give engine 1 ownership of its two outputs, start one node at
`LAUNCH` and the other at `ATTACH`, and issue one group START. IRQ0 on each engine
shows that it has taken a token.
