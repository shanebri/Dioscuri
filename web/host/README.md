# Bring your own .pio

**[Open the page](https://shanebri.github.io/bring-your-own-pio/)**

Paste an RP2040 `.pio` program and watch it race: the RP2040 and
[Dioscuri](https://github.com/shanebri/Dioscuri) run it side by side on one shared clock,
and every tick where they differ is marked. Nothing to install, and racing needs no account.

Both sides are software models running in your browser. It is not a recording of real chips.

## Submit to the gallery

Press "Submit to gallery" on the page. It opens a GitHub issue here with your program filled in.
Once it is approved, it appears in the gallery for everyone. Comment on your issue to have it removed.

## For the owner

- **Approve:** read the issue, then add the `approved` label. The program is raced again here, saved to
  `gallery/` as it was at that moment, and the page is updated. A reply on the issue says how it went.
- **Remove:** take the label off.
- `site/` is built from the Dioscuri repository (`web/build.py`), and the other files here are copies of
  its `web/host/`. Change them there.

Python runs through [Pyodide](https://github.com/pyodide/pyodide) 0.29.5 (MPL-2.0). Example programs are from
[raspberrypi/pico-examples](https://github.com/raspberrypi/pico-examples) (BSD-3-Clause). Gallery programs belong
to their authors, under the license each one states. Everything else is MIT.
