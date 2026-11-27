"""The page's browser link, run as it ships against a stand-in device.

    python3 tests/test_browser_link.py

The checks are JavaScript, in tests/browser_link.mjs, because the link is: it
is read out of web/index.html and run with the package the page vendors. This
runs them and reports their count, so tests/run_all.py counts them too.
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent


def node() -> str:
    """Where node is. A hard requirement: a check that quietly does not run is not a check."""
    exe = shutil.which("node") or shutil.which("nodejs")
    if exe:
        return exe
    nvm = sorted(pathlib.Path.home().glob(".nvm/versions/node/*/bin/node"))
    if nvm:
        return str(nvm[-1])
    print("FAIL  node is not on PATH, so the browser link cannot be run\n0/1 passed")
    sys.exit(1)


if __name__ == "__main__":
    r = subprocess.run([node(), str(HERE / "browser_link.mjs")], capture_output=True, text=True, timeout=450)
    sys.stdout.write(r.stdout)
    if r.returncode and r.stderr.strip():
        print(r.stderr.strip().splitlines()[-1])
    sys.exit(r.returncode)
