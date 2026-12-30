#!/usr/bin/env python3
"""Fetch the batch sources at their pinned commits into a new directory.

The sources belong to their authors and are not copied into this repository.
Usage: python3 test/pio_batch/fetch.py DEST
"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def main(dest):
    manifest = json.loads((HERE / "manifest.json").read_text())
    dest = Path(dest)
    for name, repo in manifest["repos"].items():
        path = dest / name
        path.mkdir(parents=True)
        for args in (
            ["init", "-q"],
            ["fetch", "-q", "--depth", "1", repo["url"], repo["commit"]],
            ["checkout", "-q", "FETCH_HEAD"],
        ):
            subprocess.run(["git", "-C", str(path), *args], check=True)
    for program in manifest["programs"]:
        data = (dest / program["repo"] / program["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == program["sha256"], program
    print(f"{len(manifest['programs'])} programs verified in {dest}")


if __name__ == "__main__":
    main(sys.argv[1])
