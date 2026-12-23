# Command reference

Every command accepts `--help`. `runthere --version` prints the version.

## Worker commands

### `runthere serve`

Share this machine. Runs until Ctrl+C, SIGTERM or a closed terminal, then cancels running jobs. If it is killed outright, jobs keep running until `serve` is started again, which stops them (see [SECURITY.md](../SECURITY.md)).

| Option | Default | Meaning |
|---|---|---|
| `--bind ADDRESS` | `0.0.0.0` | Address to listen on. `127.0.0.1` accepts only local and tunnelled connections |
| `--port N` | `7722` | TCP port |
| `--slots N` | `1` | Jobs run at once; others queue |
| `--docker IMAGE` | off | Run each job in a container from this image. The image's entrypoint applies, as with `docker run` |
| `--docker-gpus` | off | Give containers the GPUs |
| `--max-upload-mb N` | `4096` | Largest project accepted, adding up the size of every file. Each token may keep twice this in uploaded files |
| `--keep-days N` | `7` | Delete finished jobs after this long |
| `--no-code` | off | Do not open pairing on start |
| `--code-ttl SECONDS` | `600` | Lifetime of the pairing code |
| `--token-days N` | `30` | Lifetime of the token issued by pairing; `0` means no expiry |

One `serve` runs per `RUNTHERE_HOME`.

### `runthere code`

Open pairing again with a new code. Accepts `--code-ttl` and `--token-days`.

### `runthere new-token`

Create a token without pairing. The token alone is printed on stdout; it is shown once.

| Option | Default | Meaning |
|---|---|---|
| `--name TEXT` | | Label shown by `runthere tokens` |
| `--ip ADDRESS` | detected | Address the client will connect to. If `serve` is bound to one address, that address |
| `--port N` | the port `serve` last used | |
| `--token-days N` | `30` | `0` means no expiry |

### `runthere tokens`

List token IDs, creation and expiry times, and labels.

### `runthere revoke ID` / `runthere revoke --all`

Withdraw access at once. New requests are refused, and the token's queued and running jobs are cancelled. `--all` also cancels a pairing code that has not been used. `serve` deletes the token's cache within an hour.

Expiry is gentler: an expired token is refused and its queued jobs are cancelled, but a job already running finishes.

### `runthere tunnel user@server`

Forward port `--port` (default 7722) on the server's loopback address back to this machine, using `ssh -R`. On the server, use the IP `127.0.0.1`. Runs until Ctrl+C. SSH options such as keys and jump hosts come from your `~/.ssh/config`.

## Client commands

Commands that talk to a worker accept `--host NAME` to choose a saved worker.

### `runthere pair`

| Option | Meaning |
|---|---|
| `--ip ADDRESS` | Worker's address; prompted if omitted |
| `--code CODE` | Pairing code; prompted if omitted. Arguments are visible to other users of the machine, so prefer the prompt, or pipe the code in |
| `--port N` | Default `7722` |
| `--name NAME` | Name for this worker; default is its hostname. Replaces a saved worker of that name |

Saves the token and prints it on stdout.

### `runthere login [TOKEN]`

Save an existing token. Without an argument it prompts without echo, or reads a piped line. Prefer either of those to the argument, which stays in shell history and is visible to other users of the machine. Accepts `--name`.

### `runthere token`, `hosts`, `use NAME`, `forget NAME`

Print the saved token; list saved workers (`*` marks the default); change the default; delete a saved worker. Forgetting does not revoke the token on the worker.

### `runthere status`

Operating system, CPU count and load, memory, GPUs, running and queued jobs, and the Docker image if one is in use. `--json` for scripts.

### `runthere run [options] -- command [args...]`

Send a project to the worker, run a command there and stream its output. Only file contents the worker does not already hold are uploaded, and an interrupted upload continues where it can on the next run. Each job starts in a new folder holding exactly the project's files.

Symbolic links and special files are not uploaded. Neither are `.git`, `node_modules`, virtual environments, tool caches, common secret files or anything matching a line of `.runthereignore`. Each line is a shell-style pattern matched against a name or a path in the project; a leading `/` limits it to the top folder. Lines starting with `!` do not bring files back.

If an unfinished job of yours has the same command, `--env` values, timeout and files, `run` attaches to it instead of starting a second one. Ctrl+C then only stops watching.

| Option | Meaning |
|---|---|
| `--dir PATH` | Project to upload; default is the current directory. A home or root directory is refused |
| `-o`, `--output PATH` | File or folder to download when the job ends, relative to the project. Repeatable |
| `--env KEY=VALUE` | Set a variable for the job. `--env KEY` copies it from your shell, which keeps the value off the command line: use that for secrets. With `serve --docker`, a value cannot contain a line break or exceed 64 KB. Repeatable |
| `--timeout SECONDS` | Stop the job after this long |
| `-d`, `--detach` | Submit, print the job ID and return. Fetch results later with `wait -o` |
| `--no-queue` | Fail if the worker is busy instead of queueing. Checked before anything is uploaded |
| `--new` | Start another job even if the same one is unfinished |
| `--max-wait SECONDS` | Stop watching after this long and exit 75; the job continues |

The command is run directly, not through a shell. For shell syntax use `-- sh -c '...'`. Standard error of the job is merged into standard output. Jobs receive no standard input.

Outputs are also downloaded when a job fails, if they exist.

### `runthere wait JOB_ID`

Wait for a job to finish, print the last lines of its output and download results.

| Option | Default | Meaning |
|---|---|---|
| `--max-wait SECONDS` | no limit | Give up and exit 75 |
| `--tail N` | `40` | Lines of output to show; `0` for none |
| `-o PATH` | | File or folder to download; repeatable |
| `--into DIR` | `.` | Where to put downloads |

### `runthere jobs`

List jobs submitted with this token. `--json` for scripts. States: `uploading`, `queued`, `running`, `succeeded`, `failed`, `cancelled`, `timeout`, `lost` (the worker restarted while the job was unfinished).

### `runthere logs JOB_ID`

Print a job's output. `-f`, `--follow` streams until it ends; `--tail N` prints only the last lines.

### `runthere pull JOB_ID PATH...`

Download files or folders from a job. `--into DIR` chooses the destination (default `.`). Existing files are overwritten.

### `runthere cancel JOB_ID`, `runthere rm JOB_ID`

Stop a job; delete a finished job and its files from the worker. If some files cannot be deleted, `rm` says so and keeps the job.

### `runthere skill`

Print the instructions for AI agents. `--install` writes them to `~/.claude/skills/runthere/SKILL.md`; `--dir` chooses another skills folder.

## Exit codes

| Code | Meaning |
|---|---|
| job's own | `run`, `wait` and `logs --follow` pass it through |
| `0` | Success |
| `2` | Invalid command line |
| `75` | `--max-wait` elapsed; the job is still running |
| `124` | The job hit its `--timeout` |
| `125` | runthere failed: network, token, upload or download |
| `127` | The command could not be started on the worker |
| `130` | Cancelled or interrupted |
| `128 + N` | The job was killed by signal N |
| `141` | Output pipe closed, for example by `head` |

If a job succeeds but a requested download fails, `run` and `wait` exit `125`.

## Environment variables

On the client:

| Variable | Meaning |
|---|---|
| `RUNTHERE_TOKEN` | Token to use instead of the saved default (`--host` takes precedence) |
| `RUNTHERE_ADDRESS` | `host:port` override, if the worker's address changed |
| `RUNTHERE_HOME` | Where runthere keeps its files; default `~/.runthere` |

Inside every job:

| Variable | Meaning |
|---|---|
| `RUNTHERE_JOB_ID` | The job's ID |
| `RUNTHERE_CACHE` | A folder that persists between jobs of the same token |
| `PYTHONUNBUFFERED` | `1`, so output streams promptly |

Without Docker, jobs also inherit a short list from the environment of `runthere serve`: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `TMPDIR`, `TZ`, `LD_LIBRARY_PATH`, `VIRTUAL_ENV`, `HF_HOME`, `NVIDIA_VISIBLE_DEVICES`, `NVIDIA_DRIVER_CAPABILITIES`, and variables beginning `LC_`, `CUDA_`, `CONDA_` or `XDG_` unless the name contains `KEY`, `TOKEN`, `SECRET`, `PASSW`, `CREDENTIAL` or `COOKIE`. Anything else must be passed with `--env`.

## Files

| Path under `RUNTHERE_HOME` | Contents |
|---|---|
| `hosts.json` | Saved workers and their tokens, readable only by you |
| `server/` | The worker's certificate and key, token hashes, uploaded files, job files and caches |
| `cache/` | On the client, hashes of project files, so unchanged ones are not read again. Safe to delete |
