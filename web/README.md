# Bring your own .pio

A static page that runs a pasted RP2040 `.pio` program on two software models at once,
the RP2040 state machine model and the Dioscuri reference model, and marks every tick
where they differ. It is model evidence only, not RTL, gates or a board.

- `tools/pio_race.py`: the race engine. Tests: `python3 -m pytest -q test/test_pio_race.py`.
- `build.py`: copies the page, the converter and the models into one folder. See its header for the two commands.
- `worker.js`: runs that Python in the browser with Pyodide 0.29.5.
- `app.js`: playback, settings and gallery. The gallery has three stores behind one interface:
  the claude.ai artifact database (`gallery/<person>` documents, one per person), `gallery.json` with
  GitHub issues for submitting on the public page, or this browser's storage anywhere else.
- `host/`: the other files of the public repository, shanebri/bring-your-own-pio. Its workflow turns an issue
  labelled `approved` into a gallery entry and deploys the page. To update that repository, copy `host/` over it
  and rebuild its `site/` with `build.py`. Tests: `python3 -m pytest -q test/test_pio_gallery.py`.

What is compared on each tick: output levels and directions, words pushed to RX, and IRQ flags.
A tick one model spends waiting on its FIFO is hatched and holds the other model still; turn off
"Line up FIFO waits" to see the raw clocks. Inputs are a test pattern, and outputs are not wired
back to inputs. The clock divider is forced to 1, with the rate error reported in text.
