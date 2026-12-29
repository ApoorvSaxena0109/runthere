# Reuse a build on the worker

Run `sh examples/incremental-build/run.sh` from the repository root with
`runthere` and `make` on your path. The script starts a temporary worker
on this computer and builds a shopping list twice.

The first build copies both inputs and joins them into one file.

```text
$ runthere run --workspace -- make
cp heading.txt heading.out
cp body.txt body.out
cat heading.out body.out > result.txt
```

The script changes only `body.txt` on the client. The worker keeps
`heading.out` and its timestamp, so the second build skips that copy.
Here are the commands and their output without the job status messages.

```text
$ runthere run --workspace -o result.txt -- make
cp body.txt body.out
cat heading.out body.out > result.txt

$ cat result.txt
Shopping list
Pears
```

Only the final `result.txt` comes back. See [Keeping a workspace](../../docs/reference.md#keeping-a-workspace)
for how the worker handles changed files between builds.
