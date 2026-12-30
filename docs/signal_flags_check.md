# Would shared flags between the engines unlock the 18 paired programs?

Date: 2026-12-30. Chip 0x22, no RTL changes. Simulation only.

**New flags would unlock none of the 18 by themselves.** Nine can already signal
between the engines, using a bidirectional pad as the flag. The other nine are
stopped by something flags do not change.

## What the chip already has

Each engine has eight IRQ flags, but they are private to it, and the engine link
carries words only. However, a bidirectional pad driven by one engine is also an
input to both. `set pins, 1` replaces `irq set 4`, and `wait 0 gpio 3` replaces
`wait 0 irq 4`, one instruction for one. It costs one of the four pads and arrives
two clocks later than an RP2040 IRQ. No wire is needed.

## The 18

| Programs | Count | With a pad today | What new flags would add |
| --- | --- | --- | --- |
| PicoVGA `vga` with `blacklayer`, `whitelayer`, `keylayer`, `monolayer`, `rlelayer` | 6 | Signalling works. Base and layer need separate colour pins | A pad back |
| pico-extras `sd_cmd_or_dat` | 1 | Works, waiting on the clock pad itself. Command line only: data needs a third state machine | Nothing |
| Pico-PIO-USB `usb_edge_detector`, `usb_nrzi_decoder` | 2 | Works at low speed with inverted inputs and a 48 MHz chip clock. Full speed needs 96 MHz | A pad back |
| logicanalyzer `POSITIVE_CAPTURE`, `POSITIVE_CAPTURE_MEASUREBURSTS`, `FAST_CAPTURE` | 3 | No: 29 or 32 input pins, chip has 6 | Nothing: these IRQs go to the host |
| logicanalyzer `COMPLEX_CAPTURE` | 1 | No: 29 input pins | Nothing: the pins still block it |
| pico-extras `video_24mhz_composable_*` | 2 | No: 16 output pins and over 64 words | Nothing |
| pico-extras `video_htiming_states` | 1 | No: a table of instructions for another program, whose video partner needs 16 pins | Nothing |
| Pico-PIO-USB `usb_tx_dpdm` | 1 | No: side-sets two pins | Nothing: this IRQ goes to the host |
| can2040 `can2040` | 1 | No: four state machines | Nothing: still two short |

On the RP2040 a PicoVGA layer draws over the base picture on the same pins. Here
each output belongs to one engine while they run, so that overlay does not work.
Flags would not fix it.

## Evidence

[`pair_check.py`](../test/pio_batch/pair_check.py) loads both published programs,
changes only the shared IRQ instructions, and runs them on both engines.

| Check | Result |
| --- | --- |
| VGA and SD pins against RP2040 models that share IRQs | Identical apart from a fixed start offset |
| USB low-speed packets at -1.5%, 0 and +1.5% bit rate | All 12 bytes decoded, end of packet seen |
| Same runs with the pad disconnected | Every case fails, as it should |
| RTL, every clock | [21 of 21](../test/pio_batch/pair_rtl_check.json) |
| Released gate netlist, every clock | [10 of 10 selected](../test/pio_batch/pair_gate_check.json) |

The converter itself accepts four of the layers after the one-instruction change.
`vga` and `rlelayer` still need review because the host supplies jump addresses.

Limits:

- The pad is modelled with no analog delay. A slow pad could add a clock. The
  layer delay word absorbs that, but it needs measuring on the board.
- The RP2040 side is our model, not silicon.
- VGA used two groups of four colour pins and short lines, not a full picture.
  The host bus needs about 20 clocks a word, which limits pixel rate; `rlelayer`
  starved at 3 clocks a pixel with an undivided clock and was run at 8.
- USB inversion was applied to the inputs. A board needs inverters or a rewrite.

## If flags are still wanted

Smallest change: let WAIT IRQ see the other engine's flags and let a clear reach
both, behind a mode bit that is off after reset. That is an estimate of tens of
gates and one flop, not synthesized. The risk is timing: WAIT IRQ feeds the
stall decision, on the same fetch and execute logic as the slowest path in the
release (0.864 ns slack, 0.303 ns floor). It would need new layout, signoff, gate tests and
a new release.
