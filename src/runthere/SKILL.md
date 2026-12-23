---
name: runthere
description: Use before running a CPU, memory or GPU heavy command (training, large builds, test suites, data processing, rendering) when the user has paired another machine with the `runthere` tool.
---

# Offloading heavy work with `runthere`

The user owns a second machine that can run commands for you. `runthere run` sends the current project there (only what changed), runs a command, streams the output back and downloads the files you name.

## 1. Check the worker

```bash
runthere status
```

Exit code 0 means the worker is reachable. The output says whether it is `free` or `busy`, how much memory it has and whether it has a GPU (`runthere status --json` for the same as JSON).

If the command is missing or fails, tell the user what it printed and ask whether to run locally. Do not pair, create or revoke tokens, or print the token.

## 2. Run

From the project directory:

```bash
runthere run --max-wait 90 -o results/ -- python train.py
```

- Keep `--max-wait` below your own command timeout. If your tool allows longer commands, raise both.
- Name the files you need with `-o`, or use `--changed` to fetch everything the job added or modified. Everything else stays on the worker.
- A local file that differs from what the job started with is not overwritten: runthere reports a conflict and exits 125. Fetch that version into another folder with the `pull --into` command it prints.
- For pipes, `&&` or variables, use `-- sh -c 'make && ./bench > report.txt'`.
- Job output arrives on stdout. Messages from runthere arrive on stderr.

## 3. If the job is still running (exit 75)

runthere prints the command that picks the job up again, with your `-o` options. Run it until the exit code is no longer 75:

```bash
runthere wait <job-id> --max-wait 90 -o results/
```

Do not submit the job a second time.

## Work you do not need to watch

```bash
runthere run --detach -- python train.py
```

This prints the job ID and returns. Then:

```bash
runthere jobs
runthere jobs <job-id>
runthere logs <job-id> --tail 40
runthere wait <job-id> --max-wait 90 -o results/
runthere cancel <job-id>
```

If your own timeout or an interruption stops `runthere run`, run `runthere jobs` before retrying. The job may still be running. Running the same command again on unchanged files attaches to that job; `--new` starts a second one.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The job succeeded |
| 75 | Still running; use `runthere wait` |
| 124 | The job hit `--timeout` |
| 125 | runthere itself failed (network, token, upload, download). Read the message |
| 127 | The command could not start on the worker |
| 130 | The job was cancelled |
| other | The job's own exit code |

## What the job sees

- A fresh copy of the project on each run; only changed files are sent. `.git`, `node_modules`, virtual environments, `.env` files and private keys are not uploaded. List large data files in `.runthereignore`.
- The software installed on the worker, not on this machine. If a module or program is missing there, tell the user instead of installing it on their machine.
- `$RUNTHERE_CACHE`, a folder that persists between your jobs. Keep datasets and model downloads there.
- No keyboard input.

## Judgement

- Offload work that is heavy. Quick commands are faster locally.
- The worker is the user's personal machine. Run only what the task needs and cancel jobs you no longer want.
- If it is busy, say so instead of queueing more jobs (`--no-queue` fails at once rather than queueing).
- Do not send secrets with `--env` unless the user asks. If they do, use `--env KEY`, which copies the variable from the shell; `KEY=VALUE` shows the value to other users of the machine.
