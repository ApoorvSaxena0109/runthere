# Changelog

Notable changes to runthere are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/). While the version starts with 0, commands and options may still change between minor versions.

## [Unreleased]

### Changed

- When more than one worker is saved, the line that shows the job ID also names the worker.
- The `--json` replies of `run` and `wait` name the worker in `job.worker`.
- With several workers, `check --json` includes each worker's limits in `data.workers`.
- The agent skill says how to get runthere where it is missing, and `skills/runthere/SKILL.md` is a copy of it for skill directories.

### Fixed

- `pair`, `setup` and `login` with `--name` now say when the saved worker of that name had another certificate. If it was another machine, its token stays valid until it is revoked there.
- When a saved worker cannot be reached at `RUNTHERE_ADDRESS`, or shows another certificate there, the error now mentions the variable.
- `run --env NAME=VALUE` also notes that the value is visible to other users when it is a URL with a password, or the name has `PAT` as a word.
- The reference and the agent skill say that `next` is null once `run --detach` has submitted the job, and the skill says where to look for a worker's tools.

## [0.1.0] - 2026-12-24

First release.

### Added

- **Worker and pairing.** `runthere serve` turns a machine into a worker. `runthere pair` connects to it with its IP address and a one-time code and saves a token; `new-token` and `login` do the same by copying a token. `tokens` lists tokens and `revoke` withdraws them, cancelling their jobs.
- **Running jobs.** `runthere run -- <command>` (or `runthere -- <command>`) sends the current project to the worker, runs the command and streams its output. Only contents the worker does not already hold are uploaded, and an interrupted upload continues.
- **Long jobs.** A queue, `--detach`, `--timeout`, a `--max-wait` budget for the whole command, and `wait`, `jobs`, `logs`, `pull`, `cancel` and `rm`. Jobs keep running when the connection drops, and the same command on the same files attaches to its unfinished job.
- **Incremental builds.** `run --workspace` keeps a project's folder on the worker from run to run, at the same path, with what earlier jobs built in it. `run --tail N` shows only the end of the output, and one line names what the ignore rules did not upload.
- **An install script.** `install.sh` installs runthere with `uv`. It installs nothing else, starts nothing and leaves your shell's files alone.
- **Results.** `-o`, `pull` and `--changed` bring files back without overwriting local changes. Conflicts are reported, deletions are listed but never applied, and protected files such as dotfiles are written only when named.
- **Comparing machines.** `runthere check` (alias `status`) compares this machine with the worker: hardware, tools, link speed and upload size. With several saved workers it lists them all, naming the image of each one that runs jobs in Docker.
- **Access that lasts while you use it.** A token from pairing now ends after 30 days without use, and at the latest 180 days after pairing; the worker shows these terms with the code. `serve` and `code` accept `--max-days` and `--no-renew`. `check` shows your dates, `run` and `check` warn near the end, and `tokens` shows when and from where each token was last used.
- **Messages that say what to do.** A failed job is reported with its exit code; an unknown worker, job or token ID names the command that lists them; an incomplete download says how to see what the job changed.
- **Help and agent instructions.** `--help` describes every argument. The agent skill says that exit code 125 after a successful job means only the download is incomplete, and lists more commands that belong to the owner. The README has a prompt to paste to an agent.
- **No token on screen.** `runthere pair` saves the token and does not print it; `runthere token` prints it on request.
- **Pairing again keeps your cache and jobs.** A computer that pairs again gets the cache, uploaded files and jobs of its earlier token, known by a secret it holds and never by its label. Revoking the token ends that.
- **The owner stays in charge.** On the worker, `runthere worker status`, `pause`, `resume`, `cancel`, `stop` and `log` show and control what runs there.
- **A worker that is there tomorrow, if you ask.** `runthere service install`, `status` and `remove` set up an opt-in background service (systemd or launchd), with `--boot`, `--tunnel` and `--stay-awake` as separate choices. Nothing is installed without a yes.
- **Cleaning up and starting over.** On the worker, `runthere worker clean` shows what finished jobs, caches and uploads take and deletes them after a yes; `runthere worker reset` revokes everyone, replaces the certificate and deletes all job data, also only after a yes.
- **Both ends from one command (experimental).** `runthere setup user@host` installs runthere on the worker over your SSH login if needed, offers the background service there, and pairs, after showing what it will do and a typed yes.
- **Limits set by the owner.** By default a job's output is capped at 100 MB (its end is kept too), jobs run at low priority, they stop when less than 1 GB of disk is free, and a worker on battery takes no new ones (`--allow-battery`). `serve` and `service install` also accept `--max-timeout`, `--max-job-disk-mb`, `--max-memory-mb` and `--max-cpus`; memory and CPU limits that the system would not apply are refused at startup.
- **Awake while it works.** `serve` keeps the machine from sleeping while a job runs on mains power; `--stay-awake` and `--no-keep-awake` change that.
- **Several workers**, managed with `hosts`, `use`, `forget` and `--host`.
- **A worker whose address changed.** The client keeps several addresses for each worker, its `.local` name among them, and uses whichever shows the pinned certificate. `runthere address` shows or sets them, and `runthere find` searches the local network for the certificate.
- **For programs and AI agents.** `--json` prints one object with the outcome and the next command to run; exit codes are fixed; `runthere agent install` and `agent show` provide instructions for coding agents.
- `runthere tunnel` for a client that cannot reach the worker directly, over SSH.
- Optional Docker isolation with `serve --docker`, with `--docker-gpus` to give containers the GPUs and `--docker-network none` to give them no network.
- A native Windows client. The worker can run on the same PC under WSL2.
- Three examples in `examples/` that run on one computer: tests on another machine, a long job, and a script in a container without network.

### Security

- TLS 1.2 or newer, with the worker's certificate fingerprint pinned in the token. Pairing codes are never sent, work once, expire after 10 minutes and are cancelled after 5 wrong attempts.
- Tokens expire by default. Only their hashes are stored on the worker.
- Common secret files, `.git`, virtual environments and anything listed in `.runthereignore` are not uploaded.

### Known limitations

- Without `--docker`, a job can do anything the worker's user can, and can get around the limits on jobs. See [the security model](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md).
- The worker needs Linux or macOS. Windows can only be the client.
- Memory and CPU limits without Docker need Linux with systemd and delegated cgroup controllers. macOS has neither.

[0.1.0]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.0
