# Your agent edits here, the tests run on your Linux box

**For:** someone whose coding agent runs on a Mac, a Windows laptop or a small server, who has a Linux
machine they can reach, and who needs the tests to run on Linux or does not want them loading the
machine they work on.

## Commands

On the other machine (once): `runthere serve`. On yours (once): `runthere pair --ip <its address>`.
Then, in the project folder:

```sh
runthere agent install        # writes an instructions file (skill) where coding agents look for one
runthere run --json --max-wait 60 -- python3 -m unittest -v
```

The exit code is the test run's own (below: 1, then 0 after the fix). `--json` puts one object on stdout
with the outcome and the end of the output (progress lines go to stderr). If `--max-wait` runs out it exits
75 and the object's `next` field says what to run.
After the edit only the changed file was uploaded. Add `-o report.xml` to bring a report back.

The sample is three tests with one deliberate bug. `run.sh` types the commands an agent would.

## What it does not do

- It installs nothing. The test tools and dependencies must already be on the worker (activate the
  virtual environment before `runthere serve`, or use `--docker` with an image that has them).
- Each job starts in a new folder, so build outputs are not reused unless you ask for `--workspace`
  or keep them in `$RUNTHERE_CACHE`.
- Tracebacks show the worker's job folder path, not yours.
- The agent has to choose to use it. No command is redirected automatically.
- A Windows machine can be the client but not the worker (use WSL2 there).

## Run it on one computer

```sh
./run.sh                                      # with runthere installed
RUNTHERE_SRC=/path/to/checkout/src ./run.sh   # or straight from a source checkout
```

Needs Python 3.9+, the `cryptography` package and `seq`/`sed`. It starts its worker on 127.0.0.1
with temporary HOME folders and removes it on exit; your own runthere settings are not touched.
The demo worker runs with `--allow-battery --no-keep-awake`.

## Captured output

From `run.sh` on one Linux computer acting as both client and worker, run from a source checkout newer than 0.1.0.
Temporary paths are shown as `<tmp>`; job IDs and times differ on each run.

```text
(worker 'box' started on 127.0.0.1 and paired)

$ runthere run --json --max-wait 60 -- python3 -m unittest -v
runthere: uploaded project/: 2 of 2 files (1 KB sent)
runthere: job a5dd0c82a8d4 on 127.0.0.1: python3 -m unittest -v
runthere: if this is interrupted, pick the job up with: runthere wait a5dd0c82a8d4 --max-wait 60
runthere: job a5dd0c82a8d4 failed (exit 1)
{"ok": false, "command": "run", "state": "failed", "exit_code": 1, "job": {"id": "a5dd0c82a8d4", "command": ["python3", "-m", "unittest", "-v"], "state": "failed", "exit_code": 1, "changes": {"added": 0, "modified": 0, "deleted": 0, "bytes": 0}, "created": 1798109314.5132124, "started": 1798109314.5172362, "finished": 1798109314.6812737, "worker": "box"}, "output_tail": "test_boundary (test_sizes.Sizes) ... FAIL\ntest_half (test_sizes.Sizes) ... ok\ntest_reads_proc (test_sizes.Sizes) ... ok\n\n======================================================================\nFAIL: test_boundary (test_sizes.Sizes)\n----------------------------------------------------------------------\nTraceback (most recent call last):\n  File \"<tmp>/box-home/.runthere/server/jobs/a5dd0c82a8d4/work/test_sizes.py\", line 9, in test_boundary\n    self.assertEqual(human(1024), \"1 KiB\")\nAssertionError: '1024 B' != '1 KiB'\n- 1024 B\n+ 1 KiB\n\n\n----------------------------------------------------------------------\nRan 3 tests in 0.001s\n\nFAILED (failures=1)\n", "downloaded": [], "downloaded_total": 0, "conflicts": [], "conflicts_total": 0, "skipped": [], "skipped_total": 0, "unchanged_total": 0, "data": {"project": {"dir": "<tmp>/project", "files": 2}}, "error": null, "next": null}
[exit 1]

(sizes.py fixed on the client)

$ runthere run --max-wait 60 -- python3 -m unittest -v
runthere: uploaded project/: 1 of 2 files (1 KB sent)
runthere: job b9598e11fc85 on 127.0.0.1: python3 -m unittest -v
runthere: if this is interrupted, pick the job up with: runthere wait b9598e11fc85 --max-wait 60
test_boundary (test_sizes.Sizes) ... ok
test_half (test_sizes.Sizes) ... ok
test_reads_proc (test_sizes.Sizes) ... ok

----------------------------------------------------------------------
Ran 3 tests in 0.000s

OK
runthere: job b9598e11fc85 succeeded
[exit 0]
```
