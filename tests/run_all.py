"""Run every test suite. No device, no network, no sound.

    python3 tests/run_all.py

Every suite, tests/test_*.py, runs from here, and only a run of this command
counts every suite.
"""
from __future__ import annotations
import pathlib, subprocess, sys

HERE = pathlib.Path(__file__).resolve().parent
SUITES = sorted(p for p in HERE.glob("test_*.py"))

#: Each suite runs with the host's cues silenced, as the library's own
#: runner silences them: the spoken cues and tones of the experiments a
#: suite runs go nowhere, so its many short recordings never speak through
#: the speakers. A suite that checks what would be played replaces
#: `audio.play` itself.
QUIET = ("import runpy, sys\n"
         "from intomind import audio\n"
         "audio.play = lambda tone, text='': None\n"
         "sys.argv = sys.argv[1:2]\n"
         "runpy.run_path(sys.argv[0], run_name='__main__')\n")

failed, total, passed = [], 0, 0
for s in SUITES:
    r = subprocess.run([sys.executable, "-c", QUIET, str(s)], capture_output=True, text=True,
                       cwd=HERE)
    tail = [l for l in r.stdout.splitlines() if "passed" in l]
    line = tail[-1] if tail else "(no summary)"
    print(f"{s.name:24s} {line.strip()}")
    if r.returncode != 0:
        failed.append(s.name)
        for l in r.stdout.splitlines():
            if l.strip().startswith("FAIL"):
                print(f"    {l.strip()}")
        if r.stderr.strip():
            print("   ", r.stderr.strip().splitlines()[-1])
    try:
        n, d = line.split()[0].split("/")
        passed += int(n); total += int(d)
    except Exception:
        # A suite whose summary cannot be parsed would add ZERO tests to the
        # count, silently, while the run said PASS, so it is a failure.
        failed.append(f"{s.name} (no parsable 'n/n passed' summary. Its tests "
                      f"were NOT counted)")
        print(f"    FAIL: no 'n/n passed' summary; this suite was not counted")

print("-" * 52)
print(f"{passed}/{total} tests passed across {len(SUITES)} suite(s)")
if failed:
    print("FAILED SUITES:", ", ".join(failed))
sys.exit(1 if failed else 0)
