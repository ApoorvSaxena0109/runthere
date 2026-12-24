# Start a long job, close the terminal, come back for the results

**For:** someone running a training run, sweep, render or long test suite on another machine who does
not want the job tied to an open terminal.

## Commands

On the other machine (once): `runthere serve`. On yours (once): `runthere pair --ip <its address>`.

```sh
runthere run --detach -- python3 sweep.py     # prints the job ID
runthere jobs                                 # later
runthere wait <job-id> -o out/                # wait and fetch the results
```

`wait --max-wait 3` returns exit 75 while the job runs, so an agent with a command time limit can poll.
The sample is a 12-second stand-in for a long job.

## What it does not do

- **Ctrl+C in `runthere run` cancels the job.** Closing the terminal does not (`run.sh` sends the client
  the SIGHUP signal). An agent tool that interrupts a command with Ctrl+C would cancel it; use `--detach`.
- The worker must stay up. Stopping `runthere serve` cancels running jobs and a restart does not resume
  them. `runthere service install` keeps a worker running without a terminal.
- Nothing notifies you or downloads by itself; run `wait` or `pull`. Finished jobs are deleted from the
  worker after 7 days by default.

## Run it on one computer

```sh
./run.sh                                      # with runthere installed
RUNTHERE_SRC=/path/to/checkout/src ./run.sh   # or straight from a source checkout
```

Needs Python 3.9+, the `cryptography` package and `seq`/`sed`. It starts its worker on 127.0.0.1
with temporary HOME folders and removes it on exit; your own runthere settings are not touched.
The demo worker runs with `--allow-battery --no-keep-awake`.

## Captured output

From `run.sh` on one Linux computer acting as both client and worker, runthere 0.1.0.
Temporary paths are shown as `<tmp>`; job IDs and times differ on each run.

```text
(worker 'box' started on 127.0.0.1 and paired)

$ runthere run -- python3 sweep.py     (terminal closed after step 3)
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job e124744f55b7 on 127.0.0.1: python3 sweep.py
runthere: if this is interrupted, pick the job up with: runthere wait e124744f55b7
step 1/12 score -36
step 2/12 score -25
step 3/12 score -16
[client gone, exit 129]

$ runthere jobs
ID            STATE      CREATED           COMMAND
e124744f55b7  running    2026-12-24 10:23  python3 sweep.py
[exit 0]

$ runthere wait e124744f55b7 -o out/ --tail 3
step 10/12 score -9
step 11/12 score -16
step 12/12 score -25
runthere: job e124744f55b7 succeeded
runthere: downloaded 1 file(s) into <tmp>/project
[exit 0]

$ cat out/best.json
{"step": 7, "score": 0}
[exit 0]

--- leaving on purpose ---
$ runthere run --detach -- python3 sweep.py
e6bcc73c84b0

$ runthere wait e6bcc73c84b0 --max-wait 3 --tail 2
step 2/12 score -25
step 3/12 score -16
runthere: job e6bcc73c84b0 is still running. Check again with: runthere wait e6bcc73c84b0
[exit 75]

$ runthere wait e6bcc73c84b0 -o out/ --tail 1
step 12/12 score -25
runthere: job e6bcc73c84b0 succeeded
runthere: downloaded 1 file(s) into <tmp>/project
[exit 0]
```
