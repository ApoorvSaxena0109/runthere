#!/usr/bin/env python3
"""Run the test files side by side. Most of their time is spent waiting, so
several at once finish much sooner than `python -m unittest discover -s tests`.

    python tools/run_tests.py          # as many at once as there are processors
    python tools/run_tests.py -j 2
"""
import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "tests"
NO_TESTS = 5  # unittest's exit code from Python 3.12 on


def run(path: Path) -> tuple:
    began = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(TESTS), "-p", path.name, "-v"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = done.stdout.decode("utf-8", "replace")
    return path.name, done.returncode, output, time.monotonic() - began


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the test files side by side.")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2,
                        help="test files run at once (default: one per processor)")
    args = parser.parse_args()

    # The largest files take longest as a rule: start them first.
    files = sorted(TESTS.glob("test_*.py"), key=lambda path: -path.stat().st_size)
    began = time.monotonic()
    total, failed, timings = 0, [], []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for future in as_completed([pool.submit(run, path) for path in files]):
            name, code, output, seconds = future.result()
            ran = re.search(r"^Ran (\d+) tests? in", output, re.MULTILINE)
            total += int(ran[1]) if ran else 0
            timings.append((seconds, name))
            if code not in (0, NO_TESTS):
                failed.append(name)
            print(f"===== {name}: exit {code}, {seconds:.0f} s\n{output}", flush=True)

    print("Slowest: " + ", ".join(f"{name} {seconds:.0f} s"
                                  for seconds, name in sorted(timings, reverse=True)[:5]))
    print(f"Ran {total} tests from {len(files)} files in {time.monotonic() - began:.0f} s.")
    if failed or not total:
        print("FAILED: " + (", ".join(sorted(failed)) or "no tests ran"))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
