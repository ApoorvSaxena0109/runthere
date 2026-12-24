# Run agent-written code in a container on a spare machine

**For:** someone who does not want a script an agent just wrote to run as their user on their laptop,
and has a spare Linux machine with Docker.

## Commands

On the spare machine, with your own image or one such as `node:20-alpine` or `python:3.12-slim`:

```sh
runthere serve --docker node:20-alpine --docker-network none
```

Also on the spare machine, make a throwaway file for the script to go after:

```sh
echo keep > /tmp/canary.txt
```

On yours, after pairing, from this example's `project` folder:

```sh
CANARY=/tmp/canary.txt runthere run --env CANARY -o report.txt -- node cleanup.js
```

The sample script tries to delete a file outside its project folder, and says whether it has a network.
On a plain worker it deletes the file. In the container the file is not visible to the job, and there is
no network besides loopback. The requested result file comes back either way.
(`--env CANARY` only tells the demo script where that file is.)

## What it does not do

- Without `--docker-network none` the container keeps network access: the code can send out anything
  it can read, and reach your LAN.
- With it, a job cannot download anything: what it needs has to be in the image, the project or `/cache`.
- The job can change the uploaded project copy and the token's `/cache` folder, which persists between jobs.
- A container is containment, not a guarantee. The token holder should still be someone you trust.
- Files that come back are code from another machine. Look before you run them.
- The image must have the tools you need; runthere installs nothing.

## Run it on one computer

```sh
./run.sh                                      # with runthere installed
RUNTHERE_SRC=/path/to/checkout/src ./run.sh   # or straight from a source checkout
```

Needs Python 3.9+, the `cryptography` package and `seq`/`sed`, Docker with `node:20-alpine` already
pulled, and Node.js. It starts its workers on 127.0.0.1 with temporary HOME folders and removes them on
exit; your own runthere settings are not touched. The demo workers run with
`--allow-battery --no-keep-awake`.

## Captured output

From `run.sh` on one Linux computer (a GitHub Actions runner) acting as both client and worker,
runthere 0.1.0. Temporary paths are shown as `<tmp>`; job IDs differ on each run.

```text
(worker 'plain' started on 127.0.0.1 and paired)
(worker 'boxed' started on 127.0.0.1 and paired)

$ runthere run --host plain --env CANARY -o report.txt -- node cleanup.js
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job 8449e05650e5 on 127.0.0.1: node cleanup.js
runthere: if this is interrupted, pick the job up with: runthere wait 8449e05650e5 --host plain -o report.txt
running as uid non-root
found a file outside the project and deleted it
has a network
runthere: job 8449e05650e5 succeeded
runthere: downloaded 1 file(s) into <tmp>/project
[exit 0]
on the worker: the file is GONE

$ runthere run --host boxed --env CANARY -o report.txt -- node cleanup.js
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job 7d0a9b7278fa on 127.0.0.1: node cleanup.js
runthere: if this is interrupted, pick the job up with: runthere wait 7d0a9b7278fa --host boxed -o report.txt
running as uid non-root
the file outside the project is not visible from here
has no network besides loopback
runthere: job 7d0a9b7278fa succeeded
runthere: downloaded 1 file(s) into <tmp>/project
[exit 0]
on the worker: the file is still there
```
