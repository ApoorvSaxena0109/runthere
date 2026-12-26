#!/usr/bin/env python3
"""Run the test files side by side. Most of their time is spent waiting, so
several at once finish much sooner than `python -m unittest discover -s tests`.

    python tools/run_tests.py          # as many at once as there are processors
    python tools/run_tests.py -j 2

A file that is still running after --timeout seconds is stopped, and what it had
printed is shown.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "tests"
NO_TESTS = 5  # unittest's exit code from Python 3.12 on
FILE_SECONDS = 600  # well inside CI's limit for the whole job


def run(path: Path, limit: float = FILE_SECONDS) -> tuple:
    began = time.monotonic()
    # To a file, unbuffered: what a hung test printed is there, and a process it
    # left behind cannot hold a pipe open.
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            [sys.executable, "-u", "-m", "unittest", "discover", "-s", str(TESTS), "-p", path.name,
             "-v"], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        note = ""
        try:
            process.wait(limit)
        except subprocess.TimeoutExpired:
            note = f"\n{path.name} was still running and was stopped after {limit:g} s.\n"
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        log.seek(0)
        output = log.read().decode("utf-8", "replace") + note
    return path.name, process.returncode, output, time.monotonic() - began


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the test files side by side.")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 2,
                        help="test files run at once (default: one per processor)")
    parser.add_argument("--timeout", type=float, default=FILE_SECONDS,
                        help="seconds a test file may run (default: %(default)s)")
    args = parser.parse_args()

    # The largest files take longest as a rule: start them first.
    files = sorted(TESTS.glob("test_*.py"), key=lambda path: -path.stat().st_size)
    began = time.monotonic()
    total, failed, timings = 0, [], []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for future in as_completed([pool.submit(run, path, args.timeout) for path in files]):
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
