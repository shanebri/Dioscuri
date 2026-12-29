#!/usr/bin/env python3
"""Build the "Bring your own .pio" page as static files.

Usage, from the repository root:
    npm pack pyodide@0.29.5 && tar xzf pyodide-0.29.5.tgz -C SOMEWHERE
    python3 web/build.py OUT SOMEWHERE/package      # OUT must not exist
    python3 -m http.server -d OUT

The page runs tools/pio_race.py, the converter and both models unchanged, under
Pyodide. This script only copies them, and precomputes the built-in examples so
the first race starts before Python has loaded. Everything the page needs is in OUT,
apart from its web fonts, so any static host can serve it. stdlib.txt lists the
standard library files the page imports.
"""

import json
from pathlib import Path
import shutil
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]

from examples import EXAMPLES  # noqa: E402
from tools.pio_race import race  # noqa: E402

PYODIDE = "0.29.5"
FIXTURES = ROOT / "test/fixtures/pico_examples"
MODULES = sorted(p.name for p in (ROOT / "tools").glob("pio_convert*.py")) + [
    "pio_race.py", "pio_reference.py", "pioasm.py", "rp2040_pio_model.py",
]  # fmt: skip


def examples():
    for e in EXAMPLES:
        text = (FIXTURES / e["file"]).read_text()
        yield {**e, "text": text, "result": race(text, e["program"], e["settings"], **e["stim"])}


def main(out, pyodide):
    out, pyodide = Path(out), Path(pyodide)
    version = json.loads((pyodide / "package.json").read_text())["version"]
    assert version == PYODIDE, f"expected Pyodide {PYODIDE}, found {version}"
    out.mkdir(parents=True)
    for name in ("index.html", "style.css", "app.js", "worker.js"):
        shutil.copy(HERE / name, out / name)
    shutil.copy(FIXTURES / "LICENSE.TXT", out / "pico-examples-license.txt")
    modules = {name: (ROOT / "tools" / name).read_text() for name in MODULES}
    (out / "python.json").write_text(json.dumps(modules))
    for name in ("pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "pyodide-lock.json"):
        shutil.copy(pyodide / name, out / name)
    with zipfile.ZipFile(pyodide / "python_stdlib.zip") as z:
        library = {name: z.read(name).decode() for name in (HERE / "stdlib.txt").read_text().split()}
    (out / "stdlib.json").write_text(json.dumps(library))
    rows = ",\n".join(json.dumps(e, separators=(",", ":")) for e in examples())
    (out / "examples.json").write_text(f"[{rows}]\n")
    print(f"{len(MODULES)} modules, {len(EXAMPLES)} examples in {out}")


if __name__ == "__main__":
    main(*sys.argv[1:])
