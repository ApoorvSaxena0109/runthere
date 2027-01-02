---
name: runthere
description: Run heavy commands (builds, test suites, training, data processing, rendering) on another machine the user owns, with the `runthere` command. Use it before running something that needs much CPU, memory or a GPU.
---

# Running work on another machine

`runthere` sends the current project folder to another machine, runs a command there and brings results back. The user may have connected one or several other machines. Pairing and tokens are theirs: never run `pair`, `login`, `token`, `new-token`, `code`, `revoke` or `forget`, and never `use` or `rename`, which change the default or a name for every session.

## 1. See what there is

```bash
runthere check --json
```

- With one machine, `data.here` and `data.there` compare this machine with it (CPU, memory, disk, GPU, power, tool versions), `data.link` is the connection and `data.project.upload_bytes` what a run would send.
- With several, `data.workers` lists them all, each with its cores, memory, GPUs and limits but not its tools. Pick one that is reachable, free and has what the task needs, and pass `--host NAME` to `run`, which otherwise uses the default even when it is busy or paused. `runthere check --host NAME --json` shows one in detail.
- `data.there.tools` lists only a few common tools (`python3`, `node`, `gcc`, `make`, `docker`, `git`, `uv`, `ffmpeg` and the like). A tool that is not listed, such as `rustc` or `pandoc`, may well be there: try it, as in `runthere run --json -- sh -c 'command -v pandoc'`, before you say it is missing.

Quick commands are faster here. If `runthere` is missing, or no machine is reachable or suitable, tell the user. When the command is missing, also tell them how to get it, but do not install or pair it yourself: `uv tool install runthere` or `pipx install runthere` on both machines (the one that does the work must be Linux or macOS), then `runthere serve` there and `runthere pair` on this one, as https://github.com/ApoorvSaxena0109/runthere explains.

## 2. Run, then follow `next`

From the project folder:

```bash
runthere run --json --max-wait 90 -o dist -- make release
```

Keep `--max-wait` below your own command timeout. Options go before `--`; for pipes or `&&` use `-- sh -c '...'`.

`--max-wait` limits only how long you wait: the job goes on. For a command that might hang or never end, such as a test suite or one that may start a server, also pass `--timeout SECONDS`, well above the time it should need. The worker then stops it: `state` is `timeout` and the reply's `exit_code` is 124. `runthere cancel JOB_ID --json` stops a job that is already stuck.

The reply is one JSON object. **While `next` is not null, run it, as given.** Then read `state`, `job.exit_code`, `output_tail` and `error`. Note `ok`, `error`, `conflicts` and `skipped` of each `run`, `wait` or `pull` reply before you run its `next`: a `jobs`, `logs` or `check` reply only adds detail and does not repeat them. Exit code 75 means not finished, not failed: do not submit the command again. Only with `state` `failed` is 75 the job's own exit code. If `job.waits_for` is `approval`, the owner of that machine has to agree first: tell the user to run `runthere worker approve JOB_ID` there, and then go on with `next`.

In `run --json`, `data.project.left_out` lists paths excluded by ignore rules and `data.project.skipped` lists links and special files omitted from the upload. Each list shows at most 50 entries. Read `data.project.left_out_total` and `data.project.skipped_total` for the full counts.

`data.project` names the folder `run` sent. If the job misses a file, check that it is the right one (`--dir` sets it) and that the file is not one of those left out, below.

## 3. Results

- `-o PATH` (repeatable) downloads a file or folder when the job ends. `--changed` downloads everything the job added or modified, if it succeeded. Otherwise files stay on that machine.
- If `state` is `succeeded` but `exit_code` is 125, the job did its work and only the download is incomplete (`error` says why). Do not run it again: fetch what is missing with `runthere pull JOB_ID PATH --json --max-wait 90`.
- Once `run --detach` has submitted the job (`job` is set), `next` is null. Pick the job up with `runthere wait JOB_ID --json --max-wait 90`, where `JOB_ID` is `job.id`; give it the same `-o`.
- A local file that differs from what the job started with is not overwritten; `error.type` is `conflict`. To compare, fetch the job's version into a new folder: `runthere pull JOB_ID PATH --into DIR --json`.
- `output_tail` holds only the end of the output. The first compile error or failing test is often further up: once the job has finished, `runthere logs JOB_ID` (without `--json`) prints the whole log, so search it before guessing at the cause or running the job again, for example by piping it to `grep -n -m 20 -i error`.
- `runthere jobs JOB_ID --json` lists what a job changed. `runthere cancel JOB_ID --json` stops it. `runthere jobs --json` lists every unfinished job and the newest finished ones that fit within 20, the latest last.
- While a job is running, `output_tail` contains at most the last 10 lines and 2 KB, even with `runthere logs JOB_ID --tail 200 --json`. Run that command again after the job finishes to see more.

## What the job sees

- A copy of the project folder. `.git`, `.hg`, `.svn`, `node_modules`, virtual environments (including folders containing `pyvenv.cfg` or a `conda-meta/` directory), tool caches and files that usually hold secrets (`.env`, `.env.*`, `*.pem`, `*.key`, SSH keys, cloud, registry and database logins) are not uploaded; `runthere run --dry-run` lists what is left out. Other secret or key files are uploaded, after a warning if the name looks like a secret, unless listed in `.runthereignore`; list large data there too (`.gitignore` is not read).
- Linux or macOS, even when this machine runs Windows. Write the command for that machine, with `/` in paths.
- The software installed on that machine. If something is missing, choose another machine or tell the user.
- `$RUNTHERE_CACHE`, a folder that stays between your jobs: keep datasets and environments there.
- For an incremental build, `run --workspace` keeps the project's folder from run to run; fetch results before the next such run. `--tail N` returns only the last N lines.
- No keyboard input.

## Python dependencies

This builds a virtual environment once for each version of `requirements.txt`, also where `python3` cannot install pip into one. Put your own command in place of `python3 train.py`, with any `-o` before the `--`. Without a `requirements.txt`, write one that lists the packages the job imports.

```bash
runthere run --json --max-wait 90 -- sh -c 'V="$RUNTHERE_CACHE/venv-$(cksum < requirements.txt | cut -d" " -f1)"; [ -f "$V/.ok" ] || { rm -rf "$V"; { python3 -m venv "$V" >/dev/null 2>&1 || { rm -rf "$V"; python3 -m venv --without-pip --system-site-packages "$V"; }; } && "$V/bin/python" -m pip install -qr requirements.txt && touch "$V/.ok"; } && . "$V/bin/activate" && python3 train.py'
```

Windows PowerShell 5.1 (not PowerShell 7 or Git Bash) loses the double quotes inside a command. There, put a command like this one in a `.sh` file in the project and run `-- sh that-file.sh`.

## Care

- The machine is the user's own, and a job may be able to do anything they can there. Run only what the task needs.
- If `check` or `run` warns that access to the worker is ending (in `--json` output: `token.warning`), tell the user, with the date. Only they can pair again: never pair yourself.
- If a saved machine cannot be reached because its address changed, `runthere find NAME` looks for it by its certificate. It contacts every address of the local network, so ask the user before running it.
- A job on a busy machine waits in line (`state` is `queued`): keep following `next`, or tell the user. `--no-queue` fails at once instead.
- If the worker stops answering (`error.type` is `unreachable`), a job already sent may still be running there. Once it answers, run `runthere wait JOB_ID --json --max-wait 90`; do not submit the command again.
- If a `run` reply has `state` null and says the job may have been created, look with `runthere jobs --json` before submitting the command again.
- State `lost` means the job was still waiting when `serve` stopped, or the worker crashed or lost power before it ended; a job that was running when `serve` was stopped normally, as at a reboot, is `cancelled`. A file that a lost job was writing may be cut short, also one that `-o` has just downloaded: check it before relying on it. Run the job again only if that is safe.
- If a job's output says its owner cancelled it or the worker was stopped, tell the user rather than sending it again.
- The owner may limit jobs (time, memory, CPUs, output); `check` lists what applies. A job stopped by a limit says so in its output: do not retry it unchanged. If the worker is on battery, tell the user.
- If it says its owner has paused it, tell the user and do not keep retrying. Pausing, resuming and stopping the worker (`runthere worker resume`) are for its owner: do not run them unless the user asks.
- Never run `runthere serve`, `tunnel`, `setup user@host`, `worker clean` or `worker reset`: sharing a machine, setting it up and deleting are for the owner.
- Never run `runthere service install` or `service remove`. Keeping a worker running in the background is the owner's decision, made on that machine. If the worker cannot be reached, say so and suggest it to them.
- Do not send secrets with `--env` or `--env-file` unless the user asks; then write `--env KEY`, which copies the variable from your shell, never `KEY=VALUE`.
- After an interruption, `runthere jobs --json` shows what is still running. The same command on unchanged files attaches to its unfinished job.
