# RP2040 `.pio` to Dioscuri converter: specification

Status: specification for version 1, written before the implementation.

`tools/pio_convert.py` reads a Raspberry Pi `.pio` file and, for each program in
it, produces Dioscuri firmware for one engine of the 0x22 chip plus a report of
what changed, what the host must configure, and what cannot be carried over.
It is software only. The chip is frozen, so a missing feature is a finding.

## Verdicts

Each program gets exactly one verdict. The report lists every reason, with the
source line, not only the first.

| Verdict | Meaning |
| --- | --- |
| `unchanged` | Every instruction maps one to one, with the same tick timing. Only encoding and host configuration differ. |
| `converted` | The converter rewrote or added instructions, and tick timing and pin behavior are preserved. |
| `needs_edits` | A person must change the program, the host software or the wiring plan. No claim of equivalence. |
| `cannot_run` | The program needs something the chip does not have. |

The first two count as "runs". Uncertainty never rounds up: when equivalence is
not established, the verdict is `needs_edits`. Firmware is written only for
`unchanged` and `converted`, unless `--force` is given, which marks the output.

Rate and configuration are reported separately from the verdict, because most
`.pio` files take the clock and pins as runtime parameters. `configuration` is
`complete` or `incomplete` with the missing fields. A requested rate the integer
divider cannot reach within tolerance, or an SM clock above 50 MHz, makes the
verdict `needs_edits` or `cannot_run` respectively.

## Pipeline

1. **Front end.** Parse the PIO version 0 language: all directives, expressions,
   `.define`, labels, `public`, `.word`, code blocks and comments. Its output
   uses the field names of the official `pioasm -o json`. RP2350-only features
   are recognized and reported, never misparsed.
2. **Configuration.** Merge directives, then values recognized in the C SDK init
   block, then an explicit JSON sidecar, which wins. A value that depends on a
   runtime parameter is reported as missing. It is never guessed.
3. **Lowering.** Decode RP2040 words to an intermediate form, rewrite, lay out in
   64 words, and encode with the existing `pioasm.encode`.
4. **Pins.** Assign RP2040 GPIOs to Dioscuri indices, honoring contiguous OUT, SET
   and IN windows, fixed outputs 0-7, bidirectional pads (output 8-11 are inputs
   2-5) and dedicated inputs 0-1.
5. **Output.** `.asm` that reassembles to the same words, `.hex`, and a JSON report
   with register values, setup steps, pin map, verdict and reasons.

## Differences that decide the result

| Topic | RP2040 | Dioscuri | Handling |
| --- | --- | --- | --- |
| Side-set | up to 5 bits | one bit, always optional, 3 delay bits | one value bit maps; more is `needs_edits` |
| Delay with side-set | up to 15 (1 bit, not optional) | up to 7 | split into added NOPs without changing when any effect or sample occurs |
| JMP target | 5-bit absolute | paged, 64 words | lay out so no jump crosses a page, otherwise report |
| Autopull | OSR refills in the background | refills at the OUT | flag programs that can observe the difference, such as `mov x, osr` or `jmp !osre` |
| PULL with autopull | does nothing when OSR is full | always replaces OSR | rewrite only where proven equivalent, otherwise flag |
| EXEC delay | delay on OUT/MOV EXEC ignored | delay applied | drop the delay |
| EXEC data | RP2040 encoding | Dioscuri encoding | `needs_edits`; provide `translate_word` for the host |
| MOV PC / OUT PC | absolute address in data | six-bit absolute address | valid only if origin and layout are preserved |
| MOV STATUS | all ones or all zeros by FIFO level | packed FIFO levels | `needs_edits` |
| IRQ | shared by four state machines | local to one engine | self-contained use maps; signaling another state machine does not |
| IRQ `rel` | adds the state machine number | not supported | resolve for a stated state machine number |
| FIFO | 4 words, or 8 joined | 4 words | report the smaller service margin |
| Clock | 16.8 fractional divider | integer divider from 50 MHz | report the error in ppm |
| Pins | 30 | 12 outputs, 6 inputs | assign or report |

## Pass criteria

1. **Front end.** For every program in `test/fixtures/pico_examples`, the parsed
   words and metadata equal the checked-in output of the official `pioasm`.
2. **Behavior.** For every fixture given a `unchanged` or `converted` verdict, an
   independent RP2040 state machine model running the original words and
   `tools/pio_reference.py` running the converted words agree, tick by tick, on
   output levels, directions, FIFO traffic and IRQ flags under directed and seeded
   random stimulus. Each such program must actually make progress in the test.
3. **Rewrites.** Each rewrite rule has directed tests, including labels, wrap
   boundaries, taken and untaken branches, and stalls, plus a seeded random
   program test over the supported subset.
4. **Negative cases.** Each `needs_edits` and `cannot_run` reason has a test.
5. **Regression.** Existing suites pass unmodified.

The RP2040 model is our reading of the public documentation, not silicon. A pass
means agreement between two models. RTL and hardware runs are separate evidence.

## Not in version 1

Running the mass campaign, downloading programs, pairing two state machines
across both engines, splitting multi-bit side-set, and RP2350 programs.

## Fixtures

`test/fixtures/pico_examples` holds 26 `.pio` files (36 programs) copied
unmodified from `raspberrypi/pico-examples` at
`0d62f75bafc2c8120d3276c3343d1a9195e909e9`, BSD-3-Clause, license included.
`golden/*.json` was generated from them by `pioasm` 2.2 built from
`raspberrypi/pico-sdk` at `079c6f39023649b154152db30f1d781e884879bc`.
