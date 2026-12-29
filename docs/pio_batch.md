# Converter batch: 50 open-source `.pio` programs

Date: 2026-12-28. Converter at `b7acee2`, chip 0x22 (frozen). Simulation only:
no board was used.

## Result

| | Programs |
| --- | --- |
| Runs from the published file plus the host's settings | **15 of 50** |
| Also runs once the file's C setup block is removed | 4 more, **19 of 50** |
| Needs edits | 25 |
| Cannot run on this chip | 6 |

With the file alone and no host settings, only 1 of 50 gets a runs verdict.
Most projects set pins, shift direction and autopull in separate C or C++ code,
which the converter does not read. The settings were copied by hand into
[`config.py`](../test/pio_batch/config.py), with the source named beside each.

## What "runs" was checked against

All 19 passed all three:

1. **RP2040 model against chip model**, tick by tick, 135 seeded runs with random
   inputs and host traffic ([`model_check.json`](../test/pio_batch/model_check.json)).
2. **Chip RTL against chip model**, every pin on every clock
   ([`rtl_check.json`](../test/pio_batch/rtl_check.json)).
3. **Released gate netlist** (`imem64-20261209`) against chip model, same bench
   ([`gate_check.json`](../test/pio_batch/gate_check.json)).

Limits of this evidence:

- It shows the converted program behaves like the original on random stimulus.
  It does not show the protocol works with a real device.
- The RP2040 model is our reading of the datasheet, not silicon.
- Checks 2 and 3 force the clock divider to 1 and run about 6,000 clocks each.
- Not every instruction was reached everywhere: `HCSR04` 18 of 19 (the last is a
  2^32 timeout), and `djtag_tdo` 6 of 7 on RTL and gates (7 of 7 in check 1).
- Most programs have no fixed bit rate in the converter settings. A rate above
  50 MHz, or one the integer divider misses, would still rule a program out.

## What stops the other 31

Programs can have more than one blocker.

| Blocker | Programs | Kind |
| --- | --- | --- |
| Uses an IRQ shared with another state machine | 18 | Converter handles one program at a time. The chip has two engines and a word link, so some may port by hand. |
| Reads more pins than the chip's 6 inputs | 6 | Chip limit |
| Computed jumps, or instructions supplied as data | 8 | Converter cannot prove them safe |
| Side-set of more than one pin | 4 | Chip has one side-set pin; rewrites did not apply |
| Faster than 50 MHz, or a rate the divider misses | 4 | Chip limit |
| More than 12 outputs or 64 words | 3 | Chip limit |
| Nonblocking FIFO operation on a joined FIFO | 3 | Chip's FIFOs are 4 words |
| Other rules: synchronizer bypass, FIFO status, TX refill behavior | 3 | Differences in how the two chips behave |

## Update: settings read from the C code

Added 2026-12-28, after the results above. The converter now reads C blocks that set
up several programs, and separate C or C++ files
([Amendment 5](pio_converter.md#amendment-5-c-blocks-with-several-programs-and-separate-host-files)).
The 50 programs were run again with no hand-copied settings:

| Input | Run |
| --- | --- |
| `.pio` file and the project's C files | 4 of 50 |
| the same, with `--assign-pins` choosing free pins | 13 of 50 |
| the same, with pins and other run-time arguments given ([`host.json`](../test/pio_batch/host.json)) | 14 of 50 |
| `.pio` file and the hand settings, C blocks left in | 18 of 50 (was 15) |

- `ccount`, `pio_i2s_mclk` and `djtag_tdo` no longer need their C blocks removed.
  `joybus` runs once its `init` setting names the send or the receive setup, which
  have different entry points. Its C code divides integers, so with a 125 MHz system
  clock the original runs at 10.42 MHz, not 10 MHz.
- All 14 give the same program words as with the hand settings. No program that was
  blocked with hand settings now runs.
- Of 392 hand-copied fields, 218 match, 148 are not found and 26 differ. Each
  difference is explained from the source in
  [`extracted.json`](../test/pio_batch/extracted.json). Most are our choice of pin
  numbers. Two are mistakes in the hand settings: `usb_edge_detector` and
  `usb_nrzi_decoder` were swapped, and `sdio_cmd_clk` listed two of its six bypassed
  pins. Neither changes a result.
- `servo`, `pwm_one_bit_dither`, `pwm_cluster` and `cosmic_unicorn` run with hand
  settings but not from their C files. Their C code computes settings at run time,
  hides them in macros, or changes the state machine later.

## Gaps worth fixing in the converter

1. **C setup reader.** It gives up on a `.pio` file whose C block sets up several
   programs or uses a call it does not know. Fixing it moves 15 of 50 to 19 of 50
   (`ccount`, `pio_i2s_mclk`, `joybus`, `djtag_tdo`).
2. **Host settings from C or C++ files.** Without them, 49 of 50 need a
   hand-written settings file.
3. **Programs that pair two state machines.** This is the largest group, and
   the hardest. How many would port by hand has not been checked.

## How the 50 were chosen

All .pio programs in the listed repositories; drop word-for-word copies of the 36 official examples and of each other, debug variants, injected snippets, teaching demos and near-copies; then take one per repository in turn (order within a repository by SHA-256 of path:program) until 50. Chosen before the converter was run on any of them.

153 programs found, 119 unique and not official examples,
79 eligible after exclusions. The list was committed before the converter ran.
Sources and commits are pinned in [`manifest.json`](../test/pio_batch/manifest.json).
The upstream files belong to their authors, under their own licenses, and are not
copied into this repository. No license file was found for PicoVGA.

## All 50

| # | Program | Project | Result | Condition or blocker |
| --- | --- | --- | --- | --- |
| 1 | [`ccount`](https://github.com/earlephilhower/arduino-pico/blob/52b29ccd808f8e37c7ec104fd4dc453ee5c2d3c7/cores/rp2040/ccount.pio) | arduino-pico | Runs, C blocks removed | Counter only: the original reads it by injecting instructions, which was not ported |
| 2 | [`tone2`](https://github.com/earlephilhower/arduino-pico/blob/52b29ccd808f8e37c7ec104fd4dc453ee5c2d3c7/cores/rp2040/tone2.pio) | arduino-pico | Runs |  |
| 3 | [`pio_i2s_mclk`](https://github.com/earlephilhower/arduino-pico/blob/52b29ccd808f8e37c7ec104fd4dc453ee5c2d3c7/libraries/I2S/src/pio_i2s.pio) | arduino-pico | Runs, C blocks removed |  |
| 4 | [`pio_i2s_out_slave_16`](https://github.com/earlephilhower/arduino-pico/blob/52b29ccd808f8e37c7ec104fd4dc453ee5c2d3c7/libraries/I2S/src/pio_i2s.pio) | arduino-pico | Needs edits | Nonblocking PULL with a joined TX FIFO (8 words on the RP2040, 4 here) |
| 5 | [`servo`](https://github.com/earlephilhower/arduino-pico/blob/52b29ccd808f8e37c7ec104fd4dc453ee5c2d3c7/libraries/Servo/src/servo.pio) | arduino-pico | Runs |  |
| 6 | [`can2040`](https://github.com/KevinOConnor/can2040/blob/2988d4f11d8bff93f5a3d317fcd5e384a6aa3481/pio/can2040.pio) | can2040 | Needs edits | IRQ 4 links two copies of the program on different state machines |
| 7 | [`autobaud`](https://github.com/raspberrypi/debugprobe/blob/262f9625d75a2bad8d76cc228ee5e21ca3a64d3a/src/autobaud.pio) | debugprobe | Runs |  |
| 8 | [`probe`](https://github.com/raspberrypi/debugprobe/blob/262f9625d75a2bad8d76cc228ee5e21ca3a64d3a/src/probe.pio) | debugprobe | Needs edits | Jumps to an address the host sends (`out pc`); the converter cannot bound it |
| 9 | [`joybus`](https://github.com/JonnyHaystack/joybus-pio/blob/3719b26ed21636c7fa3f34a5bb97803f42413278/src/joybus.pio) | joybus-pio | Runs, C blocks removed |  |
| 10 | [`COMPLEX_CAPTURE`](https://github.com/gusmanb/logicanalyzer/blob/4e88df784e4879c1f180456a72d71910dd15faf1/Firmware/LogicAnalyzer/LogicAnalyzer.pio) | logicanalyzer | Needs edits | Started by a second state machine; reads 29 pins (6 inputs here) |
| 11 | [`FAST_CAPTURE`](https://github.com/gusmanb/logicanalyzer/blob/4e88df784e4879c1f180456a72d71910dd15faf1/Firmware/LogicAnalyzer/LogicAnalyzer.pio) | logicanalyzer | Needs edits | Reads 29 pins (6 inputs here); paired with a trigger state machine |
| 12 | [`POSITIVE_CAPTURE`](https://github.com/gusmanb/logicanalyzer/blob/4e88df784e4879c1f180456a72d71910dd15faf1/Firmware/LogicAnalyzer/LogicAnalyzer.pio) | logicanalyzer | Needs edits | Reads 32 pins (6 inputs here); flag also needs review |
| 13 | [`POSITIVE_CAPTURE_MEASUREBURSTS`](https://github.com/gusmanb/logicanalyzer/blob/4e88df784e4879c1f180456a72d71910dd15faf1/Firmware/LogicAnalyzer/LogicAnalyzer.pio) | logicanalyzer | Needs edits | Reads 32 pins (6 inputs here); flags also need review |
| 14 | [`BLAST_CAPTURE`](https://github.com/gusmanb/logicanalyzer/blob/4e88df784e4879c1f180456a72d71910dd15faf1/Firmware/LogicAnalyzer_V2/LogicAnalyzer.pio) | logicanalyzer | Needs edits | Reads 32 pins (6 inputs here) |
| 15 | [`pdm_microphone_data`](https://github.com/ArmDeveloperEcosystem/microphone-library-for-pico/blob/a837f633a6ad2bac268349df35d57e46e551f416/src/pdm_microphone.pio) | microphone-library-for-pico | Needs edits | Nonblocking PUSH with a joined RX FIFO |
| 16 | [`sdio_cmd_clk`](https://github.com/carlk3/no-OS-FatFS-SD-SDIO-SPI-RPi-Pico/blob/d5e453404cdbfaa55ab30d285b6ab0b730e84a05/src/sd_driver/SDIO/rp2040_sdio.pio) | no-OS-FatFS-SD-SDIO-SPI-RPi-Pico | Needs edits | Uses FIFO status, overwrites OSR, and bypasses input synchronizers |
| 17 | [`sdio_data_rx`](https://github.com/carlk3/no-OS-FatFS-SD-SDIO-SPI-RPi-Pico/blob/d5e453404cdbfaa55ab30d285b6ab0b730e84a05/src/sd_driver/SDIO/rp2040_sdio.pio) | no-OS-FatFS-SD-SDIO-SPI-RPi-Pico | Needs edits | Bypassed synchronizers on a clock another state machine drives; unused refill; pin index wraps |
| 18 | [`sdio_data_tx`](https://github.com/carlk3/no-OS-FatFS-SD-SDIO-SPI-RPi-Pico/blob/d5e453404cdbfaa55ab30d285b6ab0b730e84a05/src/sd_driver/SDIO/rp2040_sdio.pio) | no-OS-FatFS-SD-SDIO-SPI-RPi-Pico | Needs edits | Bypassed synchronizers on a clock another state machine drives; unused refill; pin index wraps |
| 19 | [`djtag_tdo`](https://github.com/phdussud/pico-dirtyJtag/blob/5ee44962ee7550e4e657e4881a65aa32343ae07b/jtag.pio) | pico-dirtyJtag | Runs, C blocks removed | input timing limit; host keeps TX fed; Device data must arrive within the reported input time limit |
| 20 | [`DmxInput`](https://github.com/jostlowe/Pico-DMX/blob/c8ecde5a3267867a2cdcae0995fb8bd25f7280df/extras/DmxInput.pio) | Pico-DMX | Runs | host drains RX; Original host restarts it by injecting a jump |
| 21 | [`DmxOutput`](https://github.com/jostlowe/Pico-DMX/blob/c8ecde5a3267867a2cdcae0995fb8bd25f7280df/extras/DmxOutput.pio) | Pico-DMX | Runs | Original host restarts each frame by injecting a jump |
| 22 | [`video_24mhz_composable_default`](https://github.com/raspberrypi/pico-extras/blob/52fd7a786ce47c989afeaee67e0c6aebee56ed2d/src/common/pico_scanvideo/scanvideo.pio) | pico-extras | Can't run | 16 output pins (12 here); more than 64 words after rewriting; computed jumps |
| 23 | [`video_24mhz_composable_raw1p_2cycle`](https://github.com/raspberrypi/pico-extras/blob/52fd7a786ce47c989afeaee67e0c6aebee56ed2d/src/common/pico_scanvideo/scanvideo.pio) | pico-extras | Can't run | 16 output pins (12 here); more than 64 words after rewriting; computed jumps |
| 24 | [`pwm_one_bit_dither`](https://github.com/raspberrypi/pico-extras/blob/52fd7a786ce47c989afeaee67e0c6aebee56ed2d/src/rp2_common/pico_audio_pwm/audio_pwm.pio) | pico-extras | Runs |  |
| 25 | [`video_htiming_states`](https://github.com/raspberrypi/pico-extras/blob/52fd7a786ce47c989afeaee67e0c6aebee56ed2d/src/rp2_common/pico_scanvideo_dpi/timing.pio) | pico-extras | Needs edits | IRQ 4 wakes another state machine |
| 26 | [`sd_cmd_or_dat`](https://github.com/raspberrypi/pico-extras/blob/52fd7a786ce47c989afeaee67e0c6aebee56ed2d/src/rp2_common/pico_sd_card/sd_card.pio) | pico-extras | Needs edits | IRQ 7 comes from the clock state machine; runs instructions sent by the host |
| 27 | [`usb_edge_detector`](https://github.com/sekigon-gonnoc/Pico-PIO-USB/blob/619cbf2d22bb07fe57a8c728c0a3d17b055db9d3/src/usb_rx.pio) | Pico-PIO-USB | Can't run | Needs a 96 MHz state machine clock (50 MHz here) |
| 28 | [`usb_nrzi_decoder`](https://github.com/sekigon-gonnoc/Pico-PIO-USB/blob/619cbf2d22bb07fe57a8c728c0a3d17b055db9d3/src/usb_rx.pio) | Pico-PIO-USB | Can't run | Needs a 96 MHz state machine clock (50 MHz here) |
| 29 | [`usb_tx_dpdm`](https://github.com/sekigon-gonnoc/Pico-PIO-USB/blob/619cbf2d22bb07fe57a8c728c0a3d17b055db9d3/src/usb_tx.pio) | Pico-PIO-USB | Needs edits | 48 MHz is not a whole divider of 50 MHz; side-sets two pins; cross-machine IRQ |
| 30 | [`rmii_ethernet_phy_rx_data`](https://github.com/sandeepmistry/pico-rmii-ethernet/blob/b1acd8084c273e79bf99c2f717fcf9f425b8ea37/src/rmii_ethernet_phy_rx.pio) | pico-rmii-ethernet | Runs | host drains RX |
| 31 | [`rmii_ethernet_phy_tx_data`](https://github.com/sandeepmistry/pico-rmii-ethernet/blob/b1acd8084c273e79bf99c2f717fcf9f425b8ea37/src/rmii_ethernet_phy_tx.pio) | pico-rmii-ethernet | Runs | host keeps TX fed |
| 32 | [`dvi_serialiser`](https://github.com/Wren6991/PicoDVI/blob/dccd738bfa9af75badcb32acde3e41bd6a3fa30a/software/libdvi/dvi_serialiser.pio) | PicoDVI | Can't run | Needs a 252 MHz state machine clock |
| 33 | [`tmds_encode_1bpp`](https://github.com/Wren6991/PicoDVI/blob/dccd738bfa9af75badcb32acde3e41bd6a3fa30a/software/libdvi/tmds_encode_1bpp.pio) | PicoDVI | Runs | host keeps TX fed |
| 34 | [`blacklayer`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Waits on an IRQ from the sync state machine |
| 35 | [`keylayer`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Waits on an IRQ from the sync state machine |
| 36 | [`monolayer`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Waits on an IRQ from the sync state machine |
| 37 | [`rlelayer`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Computed jumps and an IRQ from another state machine |
| 38 | [`vga`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Computed jumps and drives an IRQ for other state machines |
| 39 | [`whitelayer`](https://github.com/Panda381/PicoVGA/blob/e67d166f4fad72abee0b97d8d4b39e895dbb9762/_picovga/vga.pio) | PicoVGA | Needs edits | Waits on an IRQ from the sync state machine |
| 40 | [`encoder`](https://github.com/pimoroni/pimoroni-pico/blob/536ba404f6f576cd177ffbda295e01af839d9e7a/drivers/encoder/encoder.pio) | pimoroni-pico | Needs edits | Nonblocking PUSH with a joined RX FIFO |
| 41 | [`hub75_row`](https://github.com/pimoroni/pimoroni-pico/blob/536ba404f6f576cd177ffbda295e01af839d9e7a/drivers/hub75/hub75.pio) | pimoroni-pico | Needs edits | Side-sets two pins and the second cannot be carried |
| 42 | [`pwm_cluster`](https://github.com/pimoroni/pimoroni-pico/blob/536ba404f6f576cd177ffbda295e01af839d9e7a/drivers/pwm/pwm_cluster.pio) | pimoroni-pico | Runs | host keeps TX fed |
| 43 | [`st7789_parallel`](https://github.com/pimoroni/pimoroni-pico/blob/536ba404f6f576cd177ffbda295e01af839d9e7a/drivers/st7789/st7789_parallel.pio) | pimoroni-pico | Runs | host keeps TX fed |
| 44 | [`cosmic_unicorn`](https://github.com/pimoroni/pimoroni-pico/blob/536ba404f6f576cd177ffbda295e01af839d9e7a/libraries/cosmic_unicorn/cosmic_unicorn.pio) | pimoroni-pico | Runs | host keeps TX fed |
| 45 | [`HCSR04`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/HCSR04/HCSR04.pio) | Some_RPI-Pico_stuff | Runs |  |
| 46 | [`ledpanel`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/ledpanel/ledpanel.pio) | Some_RPI-Pico_stuff | Can't run | 14 output pins (12 here); side-sets three pins |
| 47 | [`onewire_read_byte`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/Limited_1_wire/onewire.pio) | Some_RPI-Pico_stuff | Runs | Original host starts each operation by injecting a jump |
| 48 | [`onewire_reset`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/Limited_1_wire/onewire.pio) | Some_RPI-Pico_stuff | Runs | Original host starts each operation by injecting a jump |
| 49 | [`pio_rotary_encoder`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/Rotary_encoder/pio_rotary_encoder.pio) | Some_RPI-Pico_stuff | Needs edits | Runs instructions built from pin data (`mov exec`) |
| 50 | [`Z80_read`](https://github.com/GitJer/Some_RPI-Pico_stuff/blob/0041b97507ccdcd8c5e186ca6720f67642f83ae5/Z80/Z80.pio) | Some_RPI-Pico_stuff | Needs edits | Reads 8 data pins plus an absolute pin, 16 bits at once (6 inputs here) |

## Reproduce

Needs Python 3.11 or later, pytest, cocotb 2.0.1 and Icarus Verilog 13. Gate
runs also need the netlist and IHP cell models described in `rtl.py`.

```sh
python3 test/pio_batch/fetch.py /tmp/pio-sources
python3 test/pio_batch/run.py /tmp/pio-sources /tmp/pio-out
python3 test/pio_batch/verify.py /tmp/pio-sources
python3 test/pio_batch/rtl.py /tmp/pio-sources
```
