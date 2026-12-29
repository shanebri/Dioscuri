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
| Side-set | up to 5 bits | one bit, always optional, 3 delay bits | one value bit maps; more follows Amendment 2 |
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

## Amendment 1: FIFO service conditions

The first build followed the text above literally and reported 8 of 36 programs
as running. It rejected most of the rest, including WS2812 and SPI, because the
RP2040 refills its OSR in the background and has deeper joined FIFOs. Neither
difference is visible on the pins while the host keeps up, so the rule was
stricter than the question the converter exists to answer. This amendment
replaces it. It does not permit a silent difference: each reliance is reported.

A runs verdict (`unchanged` or `converted`) may now carry **conditions**, a list
in the report and a marker in the summary. Without conditions the original
tick-exact criterion, including FIFO traffic, still applies.

| Condition | When | What must hold |
| --- | --- | --- |
| `tx_service` | autopull may refill, or TX FIFOs are joined | The host keeps TX from running dry. |
| `rx_service` | RX FIFOs are joined | The host drains RX within four words. |
| `irq_service` | the program sets or awaits a flag that nothing in the file shares | The host polls, sets or clears that local flag. |

Behavior required under `tx_service` and `rx_service`:

- **Fed.** With service maintained, pins, directions, IRQ flags, consumed TX words
  and produced RX words match on every tick, except that the RP2040 may spend one
  extra stalled tick on its first OUT after start, a constant offset afterwards.
- **Starved.** If service lapses, both machines pass through the same sequence of
  states with the same data. After removing the ticks in which each machine is
  stalled on a FIFO, the traces are identical. Only stall lengths differ.

Still `needs_edits` with autopull: reading OSR or testing `!osre`, a nonblocking
PULL, and writing OSR by MOV where the RP2040 may already have refilled it, since
that discards a word on one machine only. Also a joined FIFO whose disabled
opposite queue the program uses. A blocking PULL becomes `PULL IFEMPTY`.

Other corrections:

- Signaling another state machine is `needs_edits`, not `cannot_run`. The chip has
  two engines and a word link between them, so a manual port may exist.
- Reading more input bits than the chip has is `needs_edits` when only the unused
  upper bits differ, since a person can confirm the host ignores them.
- `cannot_run` is for a requirement with no manual route on this chip.
- A relative IRQ in a program with no peer resolves as state machine 0 when none is
  stated, and the report says which flag the host must use.
- Constant `pio_sm_exec` SET instructions issued before the state machine is
  enabled become initial X, Y, pin or direction state.

## Amendment 2: side-set on more than one pin

The chip side-sets one pin per instruction. A program with two or more side-set
value bits runs only if the other bits can be driven by something else on the
same tick. The converter keeps one bit on the hardware side-set and carries the
rest with these rewrites. A bit needs a write only at an instruction that some
incoming control-flow edge, or the start state, reaches with a different value.

| Rule | Applies when | Rewrite |
| --- | --- | --- |
| A. Free slot | the instruction is a NOP | becomes `set pins, v`, with the hardware bit on `side` |
| B. Move the operation | its operation is invisible on the pins, it has a delay of at least 1, and it cannot stall on anything but TX | `set pins, v side s`, then the operation one tick later with one less delay |
| C. Cleared by OUT | the operation is `out pins, n` and the bit is 0 there | place the pin directly above the OUT group and widen the OUT window, since OUT writes zero above `n` |
| D. Loop entry | a `jmp x--` or `jmp y--` that targets itself, entered from an instruction with spare delay | test and decrement during that delay, then enter through a `set pins, v side s` that stands for the first pass |

Rule C needs every pin-group OUT in the program to have that bit at 0 and `n` no
wider than the RP2040 group, and no MOV PINS or OUT PINDIRS. Rule D, with `T` the
tick at which the loop starts: the decrement runs at `T-2`; if X was nonzero a NOP
leads into the SET at `T` and then the loop; if X was zero a jump leads to a second
copy of the SET. Where the zero case has no free fall-through, the loop's successor
is duplicated and the jump back uses the last tick of the successor's delay.
Both paths must take exactly `X + 1` ticks and leave X as the RP2040 would.

The operations never moved are those a tick can expose: pin reads and writes, WAIT,
`jmp pin`, IRQ, PUSH, autopush, nonblocking PULL, EXEC and computed jumps.

Required behavior: pins, directions and IRQ flags stay tick-exact, with no new
tolerance. A moved PULL or OUT may consume its TX word one tick later, so the
program carries `tx_service`. Under starvation the elided traces stay identical,
which also preserves every minimum time the original guaranteed.

The search tries each side-set bit as the hardware bit and prefers a result with
fewer added words. If no assignment is exact, or the program uses SET on pins or
directions itself, or side-set pins overlap another output group, the verdict
stays `needs_edits` and names the instruction and bit that failed. Side-set of
directions follows the same rules with `set pindirs` and pads.

## Amendment 3: C startup code

The reader still never runs C. It now follows more of the straight-line setup
between `pio_sm_init` and enabling the state machine.

**Expressions.** Integer and boolean expressions are evaluated from literals,
`#define` and `const` constants in the same block, the program's public symbols,
and values the sidecar supplies for named function parameters:
`"params": {"pin_sck": 4, "cpol": false, "n_bits": 8}`. This includes shifts,
masks, casts and `a ? b : c`. An unsupplied parameter leaves the field missing and
the report names the parameter. It is never guessed. Explicit sidecar fields still win.

**Instructions issued before enable**, in order, as one sequence:

| Instruction | Result |
| --- | --- |
| SET, and MOV or OUT between registers, with known values | initial register, pin or direction state |
| `pio_sm_put` then PULL, before enable | the same, with the word consumed by the setup |
| JMP to a program address | the entry point |
| a final blocking PULL or a final WAIT PIN, GPIO | a **startup word** that runs once before the entry |
| anything else, or any of these after enable | `needs_edits`, as before |

A startup word keeps its delay and its side-set, with mandatory side-set reading as
0 when the C code sets none. It goes directly before the entry instruction, or ends
in a JMP that spends one of its own delay ticks, so the first program instruction
runs exactly as many ticks after the stall ends as on the RP2040. If neither fits,
the verdict stays `needs_edits`. A startup word is not part of the wrap loop.

Preloaded registers need RESUME at address 0. When the entry is elsewhere and there
is no startup word, address 0 holds a JMP to it. That delays only the start, which
the host chooses anyway, and touches no pin, queue or flag.

An event that satisfies a startup WAIT and ends before the engine starts is missed.
The RP2040 has the same gap, though a shorter one. The setup steps say so.

**Output inversion.** `gpio_set_outover` maps to `output_invert`, a GPIO mask. NORMAL
is no change. INVERT is exact for a pin driven only by side-set or SET: the converter
flips those values and the initial level. For any other pin it needs edits. This
covers SPI modes 2 and 3.

## Amendment 4: input timing instead of synchronizer bypass

An RP2040 program can bypass its input synchronizer. This chip cannot: IN at a core
clock edge sees the level the pin had two core clocks (40 ns) earlier. That is
invisible if the external device settles its data early enough, as SPI devices do at
moderate speed.

Bypassing is now the condition `input_timing` when the bypassed pins are read only by
IN PINS or MOV from PINS, and each read follows a change this program makes on an
output, on every path. WAIT and `jmp pin` on a bypassed pin, and reads with no such
earlier change, stay `needs_edits`.

The report states the limit. `N` is the fewest ticks from the last output change
before the read to the read itself, on any path, not counting a change made by the
reading instruction. `D` is the divider. The device's data must reach the chip, from
the output edge, within

    (N x D - 2) x 20 ns

which includes output delay, wiring, the device and input setup. If the rate is known
and this is zero or less, the verdict is `needs_edits` with the largest SM rate that
works. If the rate is unknown the report gives the formula and the smallest `D`.

For both plain SPI programs `N` is 2, so `D` must be at least 2. SCK is then at most
6.25 MHz, with 40 ns for the device. The sample is taken earlier than on the RP2040,
never later, so hold time does not get worse.

Evidence must show both sides of the limit, in the models and in RTL: a device that
settles just inside it gives the RP2040's words, and one clock later does not.

## Amendment 5: C blocks with several programs, and separate host files

The 50-program batch ([results](pio_batch.md)) found two gaps. A `.pio` file whose C
block sets up several programs, or uses a call the reader does not know, was refused
whole. And most projects configure the state machine in separate C or C++ files, so
49 of 50 programs needed settings copied by hand.

The reader still never runs C, and still never guesses. It now follows a small subset
of C by function and by statement instead of by text order.

**Input.** `--host PATH`, repeatable, names C or C++ files. A directory is searched for
C/C++ files that mention a program of the input. In the library:
`convert(text, configs, host={"name.cpp": source})`. Without it nothing changes except
that the file's own C block is read better. Host files are data. Every extracted value
in the report names its file and line.

**One program at a time.** Reading for program P starts at the function that calls
`pio_sm_init` with P's configuration. Functions that only concern other programs have
no effect on P. A call to a function whose source is present, matched by name and
argument count, is followed with its arguments bound, to a fixed depth and never
recursively. A function that returns a configuration, and one that receives it by
pointer, both work. If the starting function's own parameters are unknown and it has
exactly one call site, reading starts from that caller. If there are several possible
starting functions that give different settings, the verdict stays `needs_edits` and
the report lists them. The sidecar field `init` picks one by name.

**Configuration objects** are tracked by identity, including struct members and
globals. `pio_get_default_sm_config()` starts from the SDK's defaults, so wrap and
side-set must then be shown to match the program's own. A wrap that differs is allowed
only when the program cannot fall through its last word. When one state machine is
initialized for one program and later sent to P by an injected jump, P inherits that
machine's configuration.

**Unknown values keep their name.** A member, index or call the reader cannot evaluate,
such as `enc_pins.a` or `gpio_get(pin)`, becomes a named unknown. It is reported in
`missing_params` with its text, and `params` can supply it under that text.

| C construct | Treatment |
| --- | --- |
| `if`, `?:` with a known condition | the branch taken |
| unknown condition, branch without setup effects | ignored |
| unknown condition, branch that selects P's program over another's | P's branch, listed under `assumptions` |
| unknown condition, branch that leaves the function with an error before setup | not taken, listed under `assumptions` |
| unknown condition around P's whole initialization, with no other setup in its `else` | taken, listed under `assumptions` |
| any other unknown condition with setup effects | the affected fields are unknown |
| loop around the whole setup | one pass, with the loop variable unknown |
| loop with setup effects inside a setup | unknown, unless the bounds are known and small |
| `#ifdef` or `#if defined` of a name defined nowhere in the input | false, listed under `assumptions`. Names set by the SDK or compiler stay unknown |
| known harmless SDK calls (DMA, interrupts, pulls, GPIO function, clocks, delays, printing) | ignored |
| other unknown call between P's first configuration call and its enable | `needs_edits`, unless the sidecar lists it in `ignore_calls` |
| unknown call before P's configuration that is given P's PIO or state machine | listed under `assumptions` |
| `goto` in or around the setup | `needs_edits` |
| SM settings changed by any other function that may act on P's state machine | `needs_edits` |
| direct writes to PIO state machine registers or instruction memory | `needs_edits` |

`sm_config_set_in_pin_count` has no effect on the RP2040, which always reads 32 pins.

**Clock.** The divider is computed as the SDK does, in C integer and single-precision
arithmetic, when `clk_sys_hz` is given. Without it the rate is missing, as before. This
reports the rate the code really makes, which can differ from the rate it names.

**Injected instructions.** Host code that sends the running state machine a known
instruction this chip can also execute (a jump into P, or a word `translate_word`
accepts) gives the condition `host_exec`: the program converts, and the listed host
operations must be ported too. The report gives file, line and each instruction. An
instruction that is unknown or not translatable stays `needs_edits`.

**Pin numbers.** Most drivers take pins as arguments, so no source contains them, and
this chip has its own pins anyway. `--assign-pins` fills unknowns that are used only as
pin numbers with distinct free GPIO numbers and lists each under `assumptions`. It is
off by default. Values that are not pins are never assigned.

**Pass criteria.**

1. The 36 official programs give the same verdicts and words as before, or better with
   a reason.
2. Settings extracted from the batch sources are compared, field by field, with the
   hand-copied ones in `test/pio_batch/config.py`. Each field is a match, missing, or a
   difference explained from the source line. No unexplained difference.
3. No program that needed edits with hand settings now runs, unless the hand settings
   are shown to be wrong.
4. Programs not used while writing the reader are run through it as a held-out check,
   and their extracted settings are read against the source by hand.

## Not in version 1

Running the mass campaign, downloading programs, pairing two state machines
across both engines, and RP2350 programs.

## Fixtures

`test/fixtures/pico_examples` holds 26 `.pio` files (36 programs) copied
unmodified from `raspberrypi/pico-examples` at
`0d62f75bafc2c8120d3276c3343d1a9195e909e9`, BSD-3-Clause, license included.
`golden/*.json` was generated from them by `pioasm` 2.2 built from
`raspberrypi/pico-sdk` at `079c6f39023649b154152db30f1d781e884879bc`.

## Usage

Run from the repository root with Python 3.11 or later. The converter and both
models use the standard library. Use a fresh output directory for each run.

```sh
python3 tools/pio_convert.py test/fixtures/pico_examples/*.pio --summary
mkdir -p test/output
run=$(mktemp -d test/output/converter.XXXXXXXX)
python3 tools/pio_convert.py test/fixtures/pico_examples/*.pio -o "$run" --summary
python3 tools/pioasm.py "$run/blink/blink.asm" --imem64 --origin 0 -o "$run/rebuilt.hex"
cmp "$run/blink/blink.hex" "$run/rebuilt.hex"
python3 -m pytest -q test/test_pio_convert*.py
python3 test/run_pio_convert_rtl.py
```

To include a driver, pass each relevant source or header with `--host`.
A directory argument searches recursively for C and C++ files mentioning
a program in the input. Supply helper files explicitly if they do not name
a program. The reader never follows includes, invokes an external preprocessor or
executes the host code. For example, with a checkout in `$project` and a local profile,
run

```sh
python3 tools/pio_convert.py "$project/device.pio" --host "$project/driver.cpp" \
    --host "$project/pins.h" --config profile.json --summary
```

Add `--assign-pins` for a provisional wiring plan. This chooses distinct
available RP GPIO numbers for unresolved pin-only arguments and repeats
the analysis with those numbers. Check the resulting `assumptions` and
`pin_map` before wiring. This option supplies no clock or data parameters.

Without `--summary`, stdout is a JSON array of reports. With `-o DIR`, files
go in `DIR/<source-stem>/`, named after each program. The JSON report includes
all findings with one-based source lines, missing values, configuration,
registers, wiring, load address, label addresses, a source line per emitted
word and host setup steps where available. Each report has a `conditions`
array. An empty array on a runs verdict means the original exact comparison
applies. Each service requirement carries a `code`, a one-based source
`line` and a `message`. The summary selects one main reason and appends
the distinct condition codes, for example `[if rx_service, irq_service]`.
A successful analysis exits zero even when some programs need edits.
File errors and invalid sidecar structure give a nonzero exit.

`field_sources` maps each extracted setting to a file and one-based line.
For a setter, this is the call site. For an SDK default it is the creation
of the configuration. `candidate_inits` gives each initializer and caller.
`assumptions` lists branch choices, unknown calls given the selected PIO
or SM before configuration, explicitly ignored calls and assigned GPIOs.
A whole-initialization guard describes the path on which the driver starts
the program. Check that path against the intended use of the driver. `host_exec` lists injections into a running SM with their source
locations, RP words and, when possible, translated words. The corresponding
condition requires porting the host operation at that point in the protocol.

The report separates source GPIO configuration from physical register
values. `missing_params` lists unresolved SDK arguments, including arguments
used by an unresolved clock expression. `initial_tx` lists words the host
must queue in order before ordinary TX traffic. If present, `startup`
gives the source line, kind, emitted addresses, original `body_entry` and
its relocated `entry`. Begin at `layout.entry`. The `layout.addresses`
array still indexes the original program. Use the generated setup steps
to choose START or RESUME and to check the event window for a startup WAIT.

A successful multi-bit assignment adds a `sideset` object. `hardware_bit`
and the entries in `set_bits` and `out_clear_bits` are zero-based RP
side-set bit numbers. The lists follow physical lane order. `lines`
identifies each source line and the rule for each software-driven bit.
`hold` means the incoming state already suffices or optional side-set is
absent. `added_words` includes all branches and copies. Use the report's
actual `layout` and `pin_map` to load and wire the result.

The RTL command needs Icarus and cocotb. It reads the release source list
from `info.yaml` and creates a fresh `test/output/pio_convert_rtl.*`
directory for the build and results.

Only runs verdicts produce firmware by default. An explicit `--force` writes
a diagnostic image when encodable. Its filenames include `.forced`, the
assembly carries a warning and the report sets `forced` to true. It retains the
negative verdict. There is no substitute word for unresolved instructions,
unsupported encodings, unmappable WAITs or impossible branches. Check
`firmware` in the report. Hex files contain only contiguous four-digit words.
Use `--imem64 --origin N` with the report's `layout.origin` to reassemble them.

### Configuration

By default, `convert_file` looks for `config/<source-stem>.json` beside the
input. Use `--config PATH` to select a different sidecar for one file. The
outer keys are exact program names. For example, this is a possible explicit
profile for `blink.pio` at one million SM ticks per second.

```json
{
  "blink": {
    "set_base": 2,
    "initial_dirs": 4,
    "sm_hz": 1000000,
    "tolerance_ppm": 0
  }
}
```

| Sidecar fields | Meaning |
| --- | --- |
| `out_base`, `set_base`, `side_base`, `in_base`, `jmp_pin` | RP2040 GPIO numbers, 0 through 29 |
| `out_count`, `set_count` | Configured group widths. An OUT shift amount does not specify its pin window. |
| `in_right`, `out_right`, `autopush`, `autopull` | Booleans. SDK defaults are right shifts with automatic transfers off. |
| `push_threshold`, `pull_threshold` | 1 through 32, default 32 |
| `fifo_join` | `"none"` by default, or `"rx"` or `"tx"` |
| `entry`, `sm` | Entry offset within original program, default zero. Original SM number 0 through 3. Unshared relative IRQs default to SM 0. |
| `irq_roles` | Object keyed by **resolved** flag number, e.g. `{"4": "host", "7": "cross_sm"}`. Host means polling and setting or clearing a local flag suffices. |
| `initial_pins`, `initial_dirs`, `open_drain` | Integer masks in RP GPIO numbering, default zero. A direction bit of one enables output. Open drain declares external low-drive/release semantics. |
| `initial_x`, `initial_y`, `initial_isr`, `initial_osr` | Unsigned 32-bit preloads. Writing ISR or OSR sets its count to zero. Even OSR value zero requires a write for a full OSR. |
| `params` | Numeric or boolean bindings for arguments or the verbatim unknowns in `missing_params`, such as `pins.data`, `pins[i]` or `gpio_get(pin)`. |
| `init` | Select a named initializer or its calling function. Differing sites within the selection still require review. |
| `ignore_calls` | Array of unknown helper names whose effects the user has reviewed and accepts ignoring. Each use is reported. |
| `output_invert` | RP GPIO mask for inverted side-set or SET data, including the initial level. |
| `sync_bypass`, `sync_mask` | Boolean for all inputs or an explicit RP GPIO mask of bypassed inputs. A supplied mask takes precedence. |
| `sm_hz`, `tolerance_ppm` | Requested SM rate and allowed absolute error. Default tolerance is zero. |
| `clk_sys_hz`, `clkdiv` | Alternative rate input from the original system clock and RP 16.8 divider. Direct `sm_hz` takes precedence. |

Supply a runtime result under its name or expression in `params`. For
example, `{"params": {"delay": 1000, "gpio_get(pin)": 0}}` binds a computed
delay and an input sample. Values in the outer profile override the
corresponding extracted fields. When an unknown TX word is pulled into
OSR and copied into X, a profile supplying both `initial_osr` and `initial_x`
covers those final values. Supplying just X leaves OSR unresolved.
Queued data, counts, runtime reconfiguration and unknown instructions
still need review. Omit a host file only when the sidecar describes an
independent setup and the corresponding driver will not be used.

For example, a mode 3 profile for the second plain SPI program selects
eight-bit frames and a 25 MHz SM rate. Its SCK rate is 6.25 MHz.

```json
{
  "spi_cpha1": {
    "params": {
      "pin_mosi": 2, "pin_miso": 3, "pin_sck": 4,
      "n_bits": 8, "cpha": true, "cpol": true
    },
    "sm_hz": 25000000
  }
}
```

The reader applies directives, recognized SDK settings and finally explicit
profile fields. The expression parser handles object-like macros, typed
constants, public symbols and offsets, arithmetic, comparisons, masks,
shifts, casts, ternaries and supported SDK encoders. Integer division
truncates before conversion to float. Floating-point operations use single
precision. The SDK clock setter rounds to the nearest 1/256 for the
RP2040 build. Set `clk_sys_hz` to compute a rate from the resulting divider.
For example, dividing 125 MHz by 10 MHz with two integer operands gives
a divider of 12 and an SM rate of about 10.417 MHz.

For `input_timing`, the condition includes `line`, `N`, `min_divider`, `D`
and `limit_ns`. The last two are null until the clock is known. At D = 2
both SPI phases require a total response time of at most 40 ns. With the
fixture clock unspecified the exact condition is

> Data must reach the chip within (2 x D - 2) x 20 ns (N=2, D >= 2) of the output edge, including output delay, wiring, device response and input setup.

An unknown rate leaves `DIVIDER` null and configuration incomplete. Pin
bindings or settings needed to prove equivalence also prevent a runs verdict
when missing. For a known rate the converter checks the two neighboring
integer dividers within 1 through 65535 and selects the smaller absolute
frequency error. Signed ppm is relative to the request. The clock check
does not reproduce fractional-divider jitter or establish an external bus rate.

### Library

```python
from tools.pio_convert import parse, convert, convert_file, translate_word

source = ".program example\npull\nout pins, 1\n"
metadata = parse(source)
result, = convert(source, {"example": {
    "out_base": 2, "out_count": 1, "initial_dirs": 4, "sm_hz": 1000000
}})
print(result.verdict, result.report["registers"], result.words)
```

`parse` returns a pioasm-style dictionary. `convert` and `convert_file` return
one Result per program. Both take `host={"driver.cpp": text}` and
`assign_pins=True` as keyword arguments. Both options default off.
`convert_file` also accepts a list of paths. Set `source="device.pio"` on
`convert` to name the embedded C source in reports.
`result.write(directory)` writes that program's files.
`translate_word(word, sideset=None, *, sm=None, gpio_map=None, in_base=None,
pc_map=None, pc=None)` converts a single host-provided EXEC word or raises
ValueError. Use the JSON sideset object, absolute RP GPIO to input index
mapping, and absolute RP instruction address to Dioscuri address mapping.
For JMP supply the already-advanced Dioscuri PC. The helper cannot certify
a data stream, split one injected instruction into two, or infer the required
pin, shift or IRQ configuration.

## As built in version 1

The semantic references are [RP2040 datasheet chapter 3](https://datasheets.raspberrypi.com/rp2040/rp2040-datasheet.pdf),
the SDK [assembler grammar](https://github.com/raspberrypi/pico-sdk/blob/079c6f39023649b154152db30f1d781e884879bc/tools/pioasm/parser.yy),
the [Dioscuri ISA](isa.md) and [host register map](info.md).

* **Timing and layout.** One optional value bit has JSON size two. One
  mandatory value bit has size one. Both use Dioscuri optional side-set.
  A delay of 8 through 15 becomes an instruction with delay 7 followed by
  a NOP with delay `d - 8`. Stalls keep the first side-set and start the
  delay only on completion. For unconditional and register-tested JMPs the
  NOP comes first and carries side-set. Both paths cost `1 + d` ticks.
  JMP PIN with a long delay requires edits. Labels, entry and wrap bottom
  point to the first word, wrap top to the last. JMP paging is checked at the
  actual branch word. Direct JMP operands are program offsets relocated as
  by the RP loader. Unspecified origin loads at zero. A fixed origin or
  address data with insertion requires review.
* **Multi-bit side-set.** Try every bit on hardware and select the
  verified layout with the fewest words, then the fewest widened OUT lanes.
  The other bits form one contiguous SET window. A forward walk tracks
  possible pin values or directions and logical OSR counts together,
  starting at the configured entry and initial latches. It considers
  both outcomes of conditional jumps and follows wrap. Each SET writes
  the entire group, including any lanes that keep their previous value.
  Optional instructions without side-set leave the group alone.
* **Rules A and B.** A replaces a NOP with SET and preserves its delay.
  B issues SET on the original tick, then a pin-invisible operation with
  one less delay tick. This includes register-tested branches. Blocking
  TX may stall after the SET. A moved PULL or OUT adds `tx_service`.
  Pin reads and writes, WAIT, JMP PIN, IRQ, PUSH, automatic-push IN,
  nonblocking PULL, EXEC and computed jumps cannot move.
* **Rule C.** The zero-filled lanes of OUT PINS can clear side values.
  Place these lanes first in SET, immediately above the OUT data lanes.
  All pin OUTs must explicitly request zero there and shift at most the
  original group width. MOV PINS and OUT PINDIRS exclude this mapping.
  An additional stall check is necessary. With empty TX and autopull,
  `nop side 3` followed by `out pins, 1 side 0` clears both RP side
  bits on the first OUT attempt. A widened Dioscuri OUT leaves the extra
  lane high until retirement. The converter rejects any edge that could
  require such a change while stalled. OUT PINS cannot clear directions.
* **Rule D.** A zero-delay X-- or Y-- self-loop must have one external
  fall-through predecessor with two delay ticks still free after any
  rewrite. The test and decrement occur two ticks before the first loop
  tick. The nonzero path takes a NOP then SET and enters the original
  self-loop with one fewer iteration. The zero path jumps to another SET
  and continues at the successor. Both paths take exactly the old counter
  plus one ticks and leave the counter at `0xffffffff`. A free slot
  before the successor can hold the second SET. Otherwise a copy of a
  delayed, single-word, nonbranch successor spends its last delay tick
  jumping back. Unproved entries and exits require edits.
* **Final side-set check.** For each candidate a second bounded walk
  follows the arranged image, using the selected ROUTE, PINS and DIRS
  values. Each source boundary is identified by an image address and
  side state, at most 64 × 32 pairs. It checks the expected side state
  on the first tick and throughout the source instruction's tick budget,
  explores both paths of every conditional branch and checks the source
  edges reached, including entry, wrap, self-loops and duplicated code.
  Stalls repeat idempotent writes. The check reuses the exact pin mapping
  subsequently emitted. Program SET pin or direction writes, overlapping
  outputs, injected instructions, computed jumps, unsafe relocation,
  cross-page branches and excessive image length block conversion.
* **Computed control flow.** Insertion invalidates computed or injected
  jumps. With preserved layout at zero, OUT PC must be narrow enough to
  stay in the loaded image. MOV PC accepts plain NULL or a proven bounded
  ISR. A control-flow analysis propagates a conservative ISR width through
  OUT ISR, IN, MOV and joins. Bit 5 must be clear. The earlier five-bit
  OUT PC sentence in the ISA text conflicts with the 0x22 six-bit PC
  rule and the existing reference tests. The converter uses six bits.
  MOV/OUT EXEC delay is dropped even in diagnostic images. The instruction
  stream still requires host translation. Raw reserved encodings including
  the local HALT pattern are rejected. On RP2040 IRQ CLEAR ignores WAIT,
  so a raw word with both bits set becomes plain CLEAR.
* **Autopull and PULL.** Per section 3.5.4.2, an RP2040 OUT starting
  empty stalls even on the tick that refills OSR. A successful OUT reaching
  threshold can refill immediately, and other cycles can refill in the
  background. Dioscuri pulls and shifts together at OUT. The converter
  follows both branch paths and wrap edges, tracking every reachable pair
  of instruction and logical shifted-out count. The count starts at 32.
  Below threshold both machines hold the same data. At or above threshold
  the RP2040 may already hold the next word. A successful OUT in this state
  starts counting from zero before adding its width. A blocking PULL resets
  the count only in this state and maps to PULL IFEMPTY. Below threshold
  the barrier leaves the current word alone.
* **Service requirements.** If only explicit PULLs ever fill an empty
  OSR, the converter disables autopull and the barrier rewrite preserves
  physical FIFO timing. If autonomous refills are possible, it keeps
  autopull enabled and requires `tx_service`. A joined queue independently
  requires service of that direction within the four-word depth. Using
  the disabled direction requires edits. Under autopull, OSR reads,
  !OSRE, nonblocking PULL, and MOV OSR at a potentially empty count need
  edits. MOV OSR below threshold resets the count safely. The analysis
  also rejects a possible refill with no reachable OUT or PULL consumer.
* **Starvation counterexamples.** With joined RX, five nonblocking pushes
  and no reads retain five words on RP2040 and four on Dioscuri. With
  joined TX, a host filling available space can supply five words on
  RP2040 and four on Dioscuri. The fifth nonblocking PULL can copy X on
  Dioscuri. Neither difference produces a stall to elide. Nonblocking
  transfers that can see different service are excluded. A separate
  example is `out x, 32` followed by a permanent jump to itself at the
  next address. With autopull and two supplied words, the RP2040 can pop
  both and keep the second forever. Dioscuri pops only the first.
* **IRQ.** Relative addressing adds the SM number modulo four to the
  low two flag bits and preserves bit 2. A file-wide pass checks for
  possible sharing before applying the SM 0 default. It considers every
  possible SM for an unspecified relative operand. A collision across
  programs or a declared peer requires edits, even with a host override.
  Separate files need explicit peer information. Local flow analysis checks
  producers, consumers and pending flags across both branch paths.
  WAIT 1 IRQ consumes the flag. IRQ WAIT sets once, waits for acknowledgment,
  then starts its delay. An unpaired signal, external acknowledgment,
  wait without a producer or declared host role requires `irq_service`.
  The report names each resolved flag to service by polling between ticks.
* **Host source.** The tokenizer splices backslash-newline pairs before
  comments and literals, retaining physical source lines. A continued line
  comment hiding a PIO operation triggers review. The reader recognizes
  raw strings, character literals, digit separators and nested conditional
  directives. A bounded function index identifies embedded and separate initializers.
  The statement reader binds calls by name and arity, with up to six active
  functions and no recursion. It takes a snapshot for each configuration
  copy and SM init. Pointer arguments retain object identity. A shared
  member needs a unique writer and matching receiver. If candidates
  disagree, only their common settings are retained for diagnosis.
  A generic SDK configuration must supply compatible side-set and wrap.
  A different wrap is allowed only if no earlier word wraps and the last
  word always jumps. A proven injected jump to another loaded program can
  carry the initialized SM's configuration to that program.
* **Control flow.** The reader takes known branches. It records a choice
  between programs or a successful path past an error return. It assumes
  entry into a guarded whole initialization if the alternative has no setup
  effects, then follows statements after the guard in order. A conditional
  setter alone stays unresolved. A `do` loop ending in `while (0)` runs
  once. The reader rejects jumps and labels in followed functions, ambiguous
  overloads, omitted default arguments and unresolved template calls.
  Mutable static locals have unknown values. It considers one iteration
  around a whole setup, with an unknown loop index. Within setup it can
  execute a simple increasing loop of up to 32 iterations. Macros absent
  from the supplied input in a definedness test are reported as absent
  except for possible SDK or compiler definitions. General preprocessing,
  token pasting, arbitrary aliases and indirect calls remain outside the
  supported subset. Inputs are limited to two million characters per file,
  four million in total, and 300,000 tokens across units. There are also
  bounds on nesting, candidates, statements and expression expansion.
* **Stopped setup.** The SDK stops the SM, applies the configuration,
  clears both queues and debug flags, restarts the SM and divider, and
  injects a JMP to the entry address. This writes zero on mandatory
  side-set. Restart clears ISR and resets the shift counts to 0 in and
  32 out. X, Y, OSR data and the pin latches survive restart. The reader
  tracks pin setters, live windows, wrap, clock, queue clears and restarts
  in order. Repeated init of the same SM, ambiguous state, direct register
  writes or unmodeled calls during setup require review. It folds SET, register MOV
  and OUT, puts, known PULLs and direct JMPs in order. Each instruction
  also writes any enabled side-set bits, including implicit mandatory zero.
  A PULL with autopull and a below-threshold count leaves queued data in
  place. The report excludes words consumed during setup from `initial_tx`.
  Stopped OUTs that could stall on autopull, ambiguous background refills,
  queue overflow, disabled TX and more than four residual words require
  edits. Host writes can establish ISR count zero and OSR count zero.
  Leaving OSR untouched preserves the reset count of 32. Other final
  counts require edits. Use RESUME at PC 0 for register preloads.
* **Running injections.** The first enable ends the startup sequence.
  A known instruction accepted by `translate_word` adds `host_exec`.
  A jump needs a known target in the converted image and an unambiguous
  page. Unknown operands and untranslatable words require edits.
  Nested operations in expressions, callbacks or macros must be accounted
  for or the reader refuses the program. It also checks other functions
  for possible SM configuration and register writes. Different parameter
  names alone give no evidence that the SM is distinct. Ordinary enable,
  restart and FIFO operations in service routines stay outside startup.
  The reader does not port host code or verify its timing.
* **One-shot code.** An unresolved final blocking PULL or WAIT PIN/GPIO
  precedes the body, outside wrap. Its delay starts on release. For a
  nonzero entry, a jump can spend one delay tick. Without one, a full
  circular wrap can be cut at entry. A register preload with a nonzero
  entry and no blocking instruction uses a pin-neutral initial jump. Allow
  the extra tick before the first body instruction in that case. These
  words pass through the same side-set search, delay splitting, pin
  routing, relocation and page checks as the rest of the program.
  A startup PULL cannot use B. With a delay of two and the first word
  arriving on tick 5, B would start the body at tick 7 instead of tick 8.
  Search for an assignment that keeps the PULL in place. A WAIT pulse
  that ends before startup can be missed. Hold the event through enable
  and synchronization.
* **Output inversion.** Apply the GPIO mask to initial levels, SET and
  enabled side-set values before choosing hardware and software lanes.
  NORMAL leaves the pin alone. Inverted OUT or MOV data, changing direction,
  open drain and unproven drive paths require edits.
* **Bypassed input timing.** An unknown bypass mask covers all inputs.
  Check WAIT and JMP PIN against their individual GPIOs. For affected
  IN or MOV reads, explore the entry, both branch outcomes and wrap
  until the shortest incoming times stabilize. Keep paths with no prior
  launch distinct. Track constant output levels, so repeating a known
  value does not create an edge. OUT and register-driven MOV can launch
  new data even if neighboring bits coincide. A read uses the incoming
  age before that instruction changes outputs. Count the instruction and
  delay, with zero extra stall ticks. An OUT can launch on its completion
  tick. Changing enables and reads reachable without a launch need edits.
  The device must keep data valid across the sampling interval. When an
  output value repeats without a physical edge, the corresponding input
  must already be valid. In particular CPHA0 requires its first MISO bit
  before the first sampling edge, with the same setup margin.
  The shortest interval of N ticks gives `(N x D - 2) x 20 ns`. The
  minimum divider is `floor(2 / N) + 1`. Wider pin reads still require
  the independent upper-bit review.
* **Wiring.** The allocator searches for contiguous OUT, SET and sampled
  IN windows. WAIT addresses become mapped absolute inputs. Readback,
  PINDIRS and open drain require pads. A pad at output 8 through 11 has
  input index six lower. Windows crossing GPIO 29 or wrapping do not
  silently clip. MOV from PINS and IN PINS wider than six bits require
  edits to confirm which upper bits can be discarded. Independent hard
  pin-capacity failures still apply. Use external pull-ups
  for open drain. SDK OE inversion needs its own review. Dedicated outputs
  drive 0x01 at reset, pads reset released with high data latches. Program
  PINS and OD before DIRS while stopped. The allocator prefers matching
  dedicated reset levels, but equivalence starts after host setup. Check
  the reset interval and any driver-enable transients separately.

### Evidence and limits

To reproduce the host comparison, place the repositories at the revisions
in [the manifest](../test/pio_batch/manifest.json) under `$sources` and run

```sh
python3 test/pio_batch/extract.py "$sources" --output "$run/extracted.json"
```

The [input list](../test/pio_batch/host.json) contains only paths and
runtime parameters. The [comparison](../test/pio_batch/extracted.json)
covers three passes over 50 programs. Host files alone give four runs,
automatic pin assignment gives 13 and explicit parameters give 14.
The parameter pass matches 218 of 392 hand settings, leaves 148 missing
and finds 26 differences. Tone uses the example delay of 1000. Cosmic
Unicorn's teardown writes the display SM's pins, so its driver needs
review even with a complete pin profile. The script records
explicit settings omitted from the hand table separately in `source_only`.
It counts a field as extracted only with source evidence and fails on
an unexplained difference or a new runs verdict among the 31 previously
blocked programs. The 19 hand-configured examples include choices the
reader cannot prove, such as which Joybus entry the host will use.
HCSR04, the LED panel and the rotary encoder were held out for a separate
source check. These results concern extraction. The earlier batch model,
RTL and gate evidence applies to the earlier hand profiles.

The fixtures use explicit test profiles. Single-pin examples use GPIO 2.
Data and clock pairs use GPIOs 2 and 3, as do the quadrature inputs.
SPI uses MOSI 2, MISO 3, SCK 4, optional CS 5 and eight-bit transfers.
Both plain SPI programs have N = 2 with the SDK bypass mask on MISO.
The fixture profiles select CPOL 0. CPOL 1 inverts initial and running SCK.
The Manchester RX and differential Manchester TX profiles use a one-shot
WAIT and PULL respectively. Across all 36 programs, 23 are unchanged,
four are converted and nine need edits.
WS2812 uses 24-bit RGB and the parallel profile uses four outputs starting
at GPIO 2. The DAC drives GPIOs 2 through 6. The APA102 RGB555 alternative
has no C initializer. Its profile selects right shifts, manual pulls, the
data and clock pair and full brightness, loading 255 into ISR as described
in the source comment and Y as read by `in y, 8`. PWM uses an explicit
period preload of 15. The two NEC carrier profiles identify their peer on
IRQ 7. The I2C instruction table has no standalone initialization profile.
No example profile supplies a guessed clock.

HUB75 row uses GPIOs 2 through 6 for row data, 7 for LATCH and 8 for
active-low OEn. Bit 1 stays on hardware. B moves the 27-bit OUT and D
uses word zero for the second SET. Normal entry and wrap bottom are word
one. Check the physical OEn level before enabling the panel.

The SDK SPI CS variants still require edits. With two words queued and
eight-bit autopull, RP2040 prefetches the second word before `jmp !osre`
and keeps CS low. Dioscuri sees an empty OSR and returns to CS high.
Both variants have a directed counterexample. Separate tests retain the
original PIO words with a different host setup, selecting CPOL 0, normal
synchronized input, manual PULL IFEMPTY, eight-bit thresholds, autopush
and X = Y = 6. This sends one frame per CS assertion. Both use SCK on
hardware and B on the PULL. CPHA0 uses C for CS. CPHA1 drives CS
low through A on the front-porch NOP before the first OUT.

The front-end tests compare all 26 files and 36 programs against the entire
golden JSON, including disassembly, symbols, code blocks and language
options. Behavioral tests load original golden words into an independent
RP2040 model and emitted words into the six-bit Engine. Every qualifying
fixture runs directed stimulus and two seeded random traces with progress
and instruction coverage checks.

* **Unconditional runs.** Nine profiles use the original comparison.
  Every SM tick must match, including physical FIFO events and contents,
  programmed pin levels and directions, electrical data and enables on
  mapped outputs, and every IRQ flag. The separate unjoined UART checks
  also use this comparison.
* **Conditional runs.** Eighteen profiles run in both fed and starved modes.
  Fed traces allow at most one extra RP2040 tick, a refill stall on the
  first OUT. No other FIFO stalls are allowed. Starved traces use independent
  random host response gaps and burst lengths. Both machines must encounter
  real backpressure. Only ticks explicitly stalled on PULL, PUSH, autopull
  or autopush are removed. Delay, pin wait, IRQ wait and acknowledgment
  ticks remain. Each machine receives GPIO and host IRQ inputs by its own
  retained tick index. Address-preserving programs compare PC, delay,
  scratch registers, shift data and counts, stall reason and IRQ
  acknowledgment state on every retained tick. Expanded programs compare
  source boundaries, account for B's moved register operation and D's
  early decrement, and require exact pins, directions, IRQ and RX events.
* **Word accounting.** TX consumption means the instruction first using a
  fresh word, including a PULL barrier acquiring that word. A physical RP
  pop can precede consumption. The harness records that reservation with
  the previous OSR value and count, and compares logical OSR state until
  the consuming instruction. It compares consumed TX and produced RX words
  at each retained tick. The only TX timing adjustment is a one-tick
  deferral for a consuming PULL or OUT moved by B. Both modes also
  compare every physical TX pop
  including those on elided ticks, the complete input sequence, and every
  RX word drained or still queued. Finite traces end with no outstanding
  reservation. Queue occupancies and the wall-clock instant of prefetch
  are outside conditional equivalence.
* **Generated and mutation checks.** The exact suite includes 80 seeded
  programs. Another 256 seeded programs exercise autopull and autopush,
  with 224 accepted in both modes and 32 deliberate exclusions. Mutations
  cover a shortened split, premature wrap and retained MOV/OUT EXEC delays.
  Both service modes must also detect an extra tick, a lost RX word and
  adjacent RX words exchanged after push signaling. An additional 256
  seeded multi-bit programs include 224 accepted in both modes and 32
  deliberate exclusions. The suite detects an incorrect SET value, a
  moved delay off by one, a missing OUT extension and a missed early
  decrement. It separately corrupts the proposed wrap and OUT width
  before the static check and requires rejection. Startup and timing
  mutations include wrapping through the prefix, shortening its delay,
  omitting initial inversion and allowing one extra tick of response time.

The ordinary tick harness supplies synchronized samples. SPI timing tests
drive the RP model directly and the Dioscuri model from a two-core-clock
pipeline. An edge-driven slave responds at the stated limit and one
clock late in all four modes at D = 2, 4, 5 and 10. The service tests
also use a two-clock pipeline for SPI. The Manchester tests issue the
original setup instructions through the RP model's injection path,
including already-present and delayed events. Filtering stays off.
The tests do not equate
asynchronous sampling phases, pre-start reset waveforms, host transport
timing, same-edge host races, DMA bandwidth or analog behavior. The RP
model retries a blocked autopush IN atomically and reads the pre-refill
OSR on ambiguous background races. Such OSR observations are excluded
from runs verdicts.

### Release RTL evidence

The separate cocotb runner builds 64-word IMEM with engine link present.
The host reads the version and link capability, then loads the converted
words and reported register values over the package pins. Every clock,
including reset and loading, compares dedicated outputs, bidirectional
data and enables with the Chip reference. The twelve cases include
WS2812, UART TX, PWM, SPI CS for both phases under the separate profile,
HUB75 row, Manchester RX and differential Manchester TX. These use
synthetic 50 MHz SM ticks. Four plain SPI cases cover modes 0 through 3
with the RTL input synchronizer at D = 2 and 5. The slave responds before
the edge two or eight core clocks after the output transition, respectively.
MOSI and RX are correct at those limits. With one more clock of latency,
MOSI remains correct and RX samples the previous bit. The tests use
simulation at the package interface. External devices, gate timing,
physical waveforms and service bandwidth remain unverified.
