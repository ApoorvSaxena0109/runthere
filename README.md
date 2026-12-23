# runthere

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Run heavy commands on another machine you own, from your terminal or from an AI coding agent.** Pair two machines once with an IP address and a code, get a token, and send work to the idle one.

```bash
runthere run -o model/ -- python train.py
```

> **Status: work in progress.** This is an early snapshot. Commands are still changing and a security review is under way, so do not rely on it yet. There is no release yet: the download links below do not work. To try the current code, run `pipx install git+https://github.com/ApoorvSaxena0109/runthere`.

## The problem

AI coding agents run wherever you start them: often a small cloud VM, a shared lab server or a container reached over SSH. Everything the agent runs there, including builds, test suites, training and data processing, uses that machine's CPU and memory. Meanwhile the laptop on your desk, perhaps with more cores or an idle GPU, does little more than display text.

Using that spare machine by hand is awkward:

- A server usually cannot open a connection to a laptop on home or campus Wi-Fi.
- You have to copy the project over, keep secrets from going with it, and remember which results to copy back.
- A dropped connection can take a long job with it.
- An agent has no simple, predictable command to call, and no way to ask whether the other machine is free.

## The idea

Hosted services give you an API token, and with it you can send work to their hardware. `runthere` gives you the same convenience for hardware you already own.

You start one command on the machine that has power to spare. You pair with it once, using its IP address and a one-time code, and receive a token. Anything holding that token, whether you or an agent, can send it work. There is no account, no hosted service and no third party between your two machines.

## How it works

```
  Where you work                                  The machine lending compute
  (SSH server, agent, VM)                         (laptop, desktop, GPU box)

  runthere run -- python train.py
    1. uploads what changed       ── TLS ──▶      runthere serve
    2. streams the output         ◀───────         runs the command
    3. downloads the results      ◀───────         keeps the files until you fetch them
```

The computation is whatever command you give it. `runthere` moves the files and runs the command; it does not change your program or split it across machines.

## Why not plain SSH?

`ssh` and `rsync` can do this, and if that serves you well, keep using it. `runthere` adds:

- one command that uploads (leaving common secret files behind), runs, streams and downloads;
- jobs that keep running if the connection drops, with a queue and a free/busy status;
- tokens you can hand to an agent, set to expire and revoke, without editing `authorized_keys`;
- fixed exit codes and machine-readable output that an agent can act on.

It does not add a sandbox. Unless you use [Docker isolation](#isolating-jobs), a token lets its holder run any command as your user, which is the same power as SSH access.

## Requirements

- Python 3.9 or newer on both machines
- Linux or macOS (on Windows, use WSL2)
- Optional, on the worker: Docker for isolation, `nvidia-smi` for GPU reporting

## Install

Install on **both** machines, directly from the release:

```bash
pipx install https://github.com/ApoorvSaxena0109/runthere/releases/download/v0.1.0/runthere-0.1.0-py3-none-any.whl
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install https://github.com/ApoorvSaxena0109/runthere/releases/download/v0.1.0/runthere-0.1.0-py3-none-any.whl
```

`pipx` is available as `sudo apt install pipx` on Debian and Ubuntu, and `brew install pipx` on macOS. If the `runthere` command is not found afterwards, run `pipx ensurepath` and open a new terminal. Inside a virtual environment, `pip install` with the same URL also works.

runthere is distributed through GitHub releases only. It is not published on PyPI.

## Quick start

The **worker** is the machine that does the work. The **client** is the machine you work from.

### 1. On the worker

```bash
runthere serve
```

```
runthere 0.1.0 is sharing this machine (laptop)
  address      192.168.1.42   port 7722
  isolation    none: jobs run as you
  fingerprint  1b0a1c1f8f3e3d1b...

    Pairing code:  K7QM-3XPD

    Works once, for 10 minutes. Get another with `runthere code`.

  On the other machine:  runthere pair --ip 192.168.1.42
```

Leave it running.

### 2. On the client

```bash
runthere pair
```

```
IP address of the machine to use: 192.168.1.42
Pairing code shown on that machine: K7QM-3XPD

Paired. Token 73bd732b expires: 2027-01-22 20:59.
Saved worker 'laptop'.

Your token (keep it secret; it can run commands on that machine):

rt_eyJoIjoi...

Try it:  runthere status
```

### 3. Send it work

```bash
runthere check
```

It puts the two machines side by side (CPU, memory, disk, GPU, power and installed tools), then measures the link and says how much of the current project would have to be uploaded:

```
worker 'laptop' (192.168.1.42:7722): free (0 running, 0 queued), 1 slot(s)
          here                    there
  system  Linux x86_64            Linux x86_64
  CPU     8 CPUs, load 0.61       8 CPUs, load 0.61
  memory  3.7 GB free of 9.6 GB   3.7 GB free of 9.6 GB
  ...
link: 0.9 ms latency, 434.7 MB/s
project: 1 file(s), 1 KB; 1 KB not yet on the worker
```

This example is from a worker and a client on one machine, so both columns match.

```bash
runthere run -o model.txt -- python3 train.py
```

```
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job 1bc58572960c on 192.168.1.42: python3 train.py
training...
runthere: job 1bc58572960c succeeded
runthere: downloaded 1 file(s) into /home/you/project
```

## Using a token

If you prefer to copy a token, as you would an API key, skip pairing. On the worker, with `runthere serve` running:

```bash
runthere new-token --name my-agent
```

It prints an `rt_...` token. On the client, either set it in the environment, which needs no configuration files:

```bash
export RUNTHERE_TOKEN="rt_..."
```

or save it, and paste the token at the prompt:

```bash
runthere login
```

The token contains the worker's address. `new-token` picks the worker's network address automatically; choose another, such as a VPN address, with `--ip`.

## When the server cannot reach your laptop

A cloud or lab server usually cannot connect to a laptop behind a home or campus router. If you can SSH **from the laptop to the server**, let the laptop open the path:

| Step | Where | Command |
|---|---|---|
| 1 | Laptop, terminal A | `runthere serve --bind 127.0.0.1` |
| 2 | Laptop, terminal B | `runthere tunnel you@server` |
| 3 | Server | `runthere pair --ip 127.0.0.1` |

Jobs started on the server now run on the laptop. Keep the tunnel open and the laptop awake. A second machine that tunnels into the same server needs its own port: `serve --bind 127.0.0.1 --port 7723` and `tunnel --port 7723`.

A mesh VPN such as Tailscale or WireGuard also works: run `runthere serve` normally and pair with the worker's VPN address.

## For AI coding agents

An agent offloads work only if it knows that it can. On the machine where the agent runs, install the bundled skill:

```bash
runthere agent install
```

It writes the skill to `~/.agents/skills/runthere` and links it into `~/.claude/skills`; `--project` does the same inside the current project. For an agent that reads neither, `runthere agent show` prints the instructions.

Agents can rely on this behaviour:

- stdout carries only job output; messages from runthere go to stderr.
- The exit code is the job's own, with reserved codes for runthere's failures.
- `--max-wait` bounds the whole command (upload, waiting and download), so it returns before the agent's own command timeout with exit `75`.
- `--json` prints one object with the job's state, the end of its output, what was downloaded and `next`: the command to run next, until there is none ([reference](docs/reference.md#output-for-programs)).

See [docs/agents.md](docs/agents.md) for the full guide.

## Running jobs

**What is uploaded.** The current directory, or `--dir`; after the first run, only files the worker does not already hold are sent. These are always left out: `.git`, `node_modules`, virtual environments, tool caches such as `__pycache__`, and common secret files (`.env`, `*.pem`, `*.key`, SSH and cloud credentials). Add your own patterns, one per line, to `.runthereignore`. Symbolic links are not uploaded. The list is a safety net, not a secret scanner.

**Results.** Files the job writes stay on the worker until you fetch them: name them with `-o`, or take everything the job added or modified with `--changed`. A local file that differs from what the job started with is not overwritten; runthere reports the conflict instead ([the rules](docs/reference.md#getting-results)). `runthere jobs <job-id>` shows what a job changed. Finished jobs are deleted after 7 days.

**Dependencies.** Jobs use the software already on the worker. Activate the right virtual or conda environment *before* starting `runthere serve`, or use Docker with an image that has what you need.

**Large datasets.** Each job starts from a fresh copy of your project. Keep data in `$RUNTHERE_CACHE`, a folder on the worker that persists between your jobs:

```bash
runthere run -- sh -c 'test -f "$RUNTHERE_CACHE/data.bin" || ./download.sh "$RUNTHERE_CACHE"; python train.py'
```

**Long jobs.** Detach, then come back:

```bash
runthere run --detach -- python train.py
```

```bash
runthere logs <job-id> --follow
```

```bash
runthere wait <job-id> -o checkpoints/
```

**Interrupting.** Ctrl+C in `runthere run` cancels the job it started. A lost connection or a killed client does not. Running the same command on the same files attaches to the unfinished job; `--new` starts another.

## Isolating jobs

By default a job runs as your user on the worker, as if you had typed it there. To confine each job to a throwaway container:

```bash
runthere serve --docker python:3.12-slim
```

For GPU jobs, with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) installed:

```bash
runthere serve --docker pytorch/pytorch:latest --docker-gpus
```

A container sees only the job's project folder and your cache folder. It keeps network access.

## Commands

| On the worker | |
|---|---|
| `runthere serve` | Share this machine |
| `runthere code` | Show a new pairing code |
| `runthere new-token` | Create a token to use elsewhere |
| `runthere tokens` | List issued tokens |
| `runthere revoke <id>` or `--all` | Withdraw access |
| `runthere tunnel user@host` | Make this machine reachable from an SSH server |

| On the client | |
|---|---|
| `runthere pair` | Connect with IP and code |
| `runthere login` | Save a token created elsewhere |
| `runthere check` (or `status`) | This machine against the worker: hardware, tools, link, upload size. With several workers, one line each |
| `runthere run -- <command>` | Run a command on the worker |
| `runthere wait`, `jobs`, `logs`, `pull`, `cancel`, `rm` | Manage jobs |
| `runthere hosts`, `use`, `forget`, `token` | Manage saved workers |
| `runthere agent install`, `agent show` | Install or print instructions for agents |

Every command accepts `--help`. All options, environment variables and exit codes are in [docs/reference.md](docs/reference.md).

## Security

A token is permission to run code on your machine. Use runthere on a network you trust, a VPN or an SSH tunnel; do not expose its port to the internet. Read [SECURITY.md](SECURITY.md) before giving a token to anyone or anything else.

## Troubleshooting

| Problem | What to do |
|---|---|
| `cannot reach ...` | Check that `runthere serve` is running. Allow TCP port 7722 through the worker's firewall (for example `sudo ufw allow 7722/tcp`), or use `runthere tunnel`. |
| `no active pairing code` | Codes work once and expire after 10 minutes. Run `runthere code` on the worker. |
| `certificate does not match` | That address now belongs to another machine, or the connection is being intercepted. Check which, then pair again. |
| `command not found` inside a job | Start `runthere serve` from a shell in which the command works. |
| Worker under WSL2 is unreachable | WSL2 has its own network layer. Use `runthere tunnel` or a VPN. |
| The default worker's IP address changed | Set `RUNTHERE_ADDRESS=new-ip:7722`, or pair again. |

## Status and limitations

This is version 0.1.0.

- The test suite covers pairing, tokens, job execution, transfers and failure handling. CI runs it on Linux and macOS.
- Runs between two separate network hosts have been checked using a Linux machine and a Linux container, directly and through the SSH reverse tunnel.
- GPU reporting and `--docker-gpus` have **not** been tried on real GPU hardware. Reports are welcome.
- runthere is not a cluster scheduler. It does not split one computation across machines, redirect programs automatically or forward keyboard input to jobs.
- Only missing content is uploaded. A download fetches each file whole unless an identical copy is already there.

## Uninstall

```bash
pipx uninstall runthere
```

runthere keeps its tokens, certificate and job files in `~/.runthere`; delete that folder to remove them. If you installed the agent skill, delete `~/.agents/skills/runthere` and `~/.claude/skills/runthere`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

runthere is released under the [MIT License](LICENSE).

Its one direct dependency, [cryptography](https://github.com/pyca/cryptography) (Apache-2.0 or BSD-3-Clause), brings in cffi (MIT-0) and pycparser (BSD-3-Clause). Your package manager installs them; they are not bundled with runthere.

Product names mentioned here belong to their owners. runthere is an independent project and is not affiliated with or endorsed by them.
