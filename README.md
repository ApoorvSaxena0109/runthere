<!-- i18n-languages:start -->
English · [繁體中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-TW.md) · [简体中文](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.zh-CN.md) · [日本語](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ja.md) · [Español](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.es.md) · [한국어](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.ko.md) · [Português (Brasil)](https://github.com/ApoorvSaxena0109/runthere/blob/main/i18n/README.pt-BR.md)
<!-- i18n-languages:end -->

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-dark.svg">
  <img alt="runthere" src="https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/logo-light.svg" width="320">
</picture>

[![CI](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml/badge.svg)](https://github.com/ApoorvSaxena0109/runthere/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/runthere?cacheSeconds=3600)](https://pypi.org/project/runthere/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/ApoorvSaxena0109/runthere/blob/main/pyproject.toml)
[![Platforms: Linux, macOS, Windows client](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows%20client-blue.svg)](https://github.com/ApoorvSaxena0109/runthere#readme)

### Give your coding agent a second computer

runthere is a command-line tool that lets **your coding agent run builds, tests and training on another computer you own.** Pair the two once with a short code. There is no account, no cloud and no SSH server: the computers talk directly over TLS, and the worker is known by its pinned certificate.

```bash
# on both computers
uv tool install runthere

# on the other computer: shows a pairing code
runthere serve

# on this one: type the code once
runthere pair --ip ADDRESS
```

Then run anything there and get the results back:

```bash
runthere run -o model/ -- python3 train.py
```

Your agent can use it too. Ask:

> Train this on my desktop and bring the model back.

It checks what the other computer has, sends the project, waits for the job and brings the results back. Claude Code, Codex, Cursor and Gemini CLI learn the commands from a skill that `runthere agent install` writes. On the other computer you can watch, stop or cut off its jobs at any time.

**What it is not:** a sandbox. Without `--docker` a job can do whatever your user can do on the worker.

**Why not `ssh` and `rsync`?** With them, you or your agent write the exclude list, keep the job alive if the connection drops and work out what to copy back. `runthere run` leaves out common secret files by default, queues the job and keeps it running without the connection, and does not overwrite files you edited meanwhile. The worker needs no SSH server.

> **Status:** version 0.1.6; commands may still change. Runs on Linux and macOS, with a Windows client.

Only one computer? You can try it on itself in a minute: see the [quick start](#quick-start).

![Two terminals: runthere serve on the desktop shows a pairing code; on the laptop, runthere pair takes it and runthere run runs the tests on the desktop and brings the report back.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo.svg)

*Real output, recorded between two containers named laptop and desktop on one computer. Lines are shortened with "..."; typing and pauses are paced for reading.*

![A Linux computer and a MacBook: the tests pass on the Linux computer, runthere check compares the two over Tailscale, and runthere run sends the project, runs the same tests on the MacBook and brings test-report.txt back.](https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/docs/assets/demo-tailscale.svg)

*A real run between two different computers, a Linux desktop and a MacBook, over Tailscale. The Tailscale address is hidden and the pairing step is not shown; nothing else is edited except the pauses between steps, which are shortened.*

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Everyday use](#everyday-use)
- [Several machines](#several-machines)
- [Use it from an AI agent](#use-it-from-an-ai-agent)
- [Safety](#safety)
- [Documentation](#documentation)
- [Contributing and license](#contributing-and-license)

## Install

Install it on **both** machines. You need Python 3.9 or newer. The worker needs Linux or macOS; the client can also be [Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows). Use either [uv](https://docs.astral.sh/uv/):

```bash
uv tool install runthere
```

or [pipx](https://pipx.pypa.io/):

```bash
pipx install runthere
```

or [Homebrew](https://brew.sh/):

```bash
brew install ApoorvSaxena0109/tap/runthere
```

Check it with `runthere --version`. If the command is not found, run `uv tool update-shell` or `pipx ensurepath` and open a new terminal. These install the latest release, from [PyPI](https://pypi.org/project/runthere/) or through the Homebrew tap. Each version also has a wheel and its checksums on the [releases page](https://github.com/ApoorvSaxena0109/runthere/releases). [Other ways to install](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#install).

## Quick start

The **worker** is the machine that does the work. The **client** is the machine you type on. The client has to be able to reach the worker: same network, or a VPN. (If it cannot, but you can SSH from the worker to the client, use the [SSH tunnel](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#when-the-client-cannot-reach-the-worker).)

With only one computer, you can try it on itself: in step 1 run `runthere serve --bind 127.0.0.1`, in step 2 (in a second terminal) `runthere pair --ip 127.0.0.1 --name trial`. The name step 3 prints is then this computer's own. Afterwards, `runthere forget trial` deletes the saved worker and prints how to revoke its token.

### 1. On the worker: start sharing

```bash
runthere serve
```

It prints its address and a one-time pairing code:

```text
runthere 0.1.6 is sharing this machine (laptop)
  address      192.168.1.42   port 7722
  isolation    none: jobs run as you
  fingerprint  0e0f51542e74c985...
  sleep        not held now; held while jobs run on mains power (sleep and idle)
  limits       output 100 MB a job, nice 10, jobs stop under 1024 MB of free disk, no new jobs on battery

    Pairing code:  DTWJ-KXTH

    Works once, for 10 minutes. Get another with `runthere code`.
    Whoever pairs with it gets access that ends after 30 days without use, at the latest 2027-06-22 08:02.

  On the other machine (install runthere there first):  runthere pair --ip 192.168.1.42
  If it cannot connect at all, allow TCP port 7722 through this machine's firewall.
```

Leave it running, or later [set it up once as a background service](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#keep-the-worker-running).

### 2. On the client: pair

Use the address your worker printed, and type the code when asked:

```bash
runthere pair --ip 192.168.1.42
```

It answers `Paired.` and says until when the access lasts. The token is saved for you and not shown; `runthere token` prints it when you need it elsewhere, and it should be treated like a password.

If you already have SSH access to the worker, `runthere setup user@host` on the client does steps 1 and 2 after showing what it will do and asking. It is [experimental](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#both-ends-at-once-over-ssh-experimental).

### 3. On the client: run your first job

```bash
mkdir -p ~/runthere-test && cd ~/runthere-test
runthere run -- uname -n
```

The name it prints is the worker's, not this machine's. Now send a file, run it there and fetch what it wrote:

```bash
echo 'print("made on the worker", file=open("result.txt", "w"))' > job.py
runthere run -o result.txt -- python3 job.py
cat result.txt
```

In Windows PowerShell or Command Prompt, some of these lines do not work as written: use [the ones for Windows](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#windows).

## Everyday use

Run these on the client, inside your project folder.

| To do this | Type |
|---|---|
| Run a command and fetch a file or folder | `runthere run -o dist/ -- make release` |
| Fetch everything the job added or changed | `runthere run --changed -- make` |
| Use shell syntax such as `&&` or pipes | `runthere run -- sh -c 'make && make test'` |
| Build again from where the last run stopped | `runthere run --workspace --tail 30 -- make` |
| Start a long job and leave | `runthere run --detach -- python3 train.py` |
| Come back for it (it prints the job ID) | `runthere wait <job-id> -o checkpoints/` |
| Compare this machine with the worker | `runthere check` |
| See your jobs | `runthere jobs` |

- **What is sent:** the current folder; after the first time, only what changed. `.git`, `.hg`, `.svn`, `node_modules`, virtual environments (including folders containing `pyvenv.cfg` or a `conda-meta/` directory), caches and files that usually hold secrets (`.env`, `*.pem`, `*.key`, SSH keys, cloud, registry and database logins) are left out: see [the full list](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#what-is-sent-to-the-worker). Any other secret or key file is uploaded, after a warning if its name looks like a secret, unless it is listed in a `.runthereignore` file. `runthere run --dry-run` shows what would be sent.
- **What comes back:** only what you ask for. A file you have changed yourself in the meantime is not overwritten.
- **Software:** jobs use what is installed on the worker, and runthere installs nothing. `node_modules` and virtual environments are not sent, so the job installs the project's packages, e.g. `runthere run --workspace -- sh -c 'npm install && npm test'`. For Python, activate an environment *before* `runthere serve`, or [use Docker](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#run-jobs-in-docker).
- **Ctrl+C** cancels the job, and says so if the worker cannot be reached to do it. A lost connection does not.
- **Your worker stays usable:** jobs run at low priority, their output is capped, and a laptop on battery takes no new ones (`serve --allow-battery` changes that). You can also [limit time, disk, memory and CPUs](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#limits-on-jobs).
- **You can have the last word:** with `runthere serve --approve`, a job waits until you look at it and agree, with `runthere worker approve` on the worker. Useful when [an agent sends the jobs](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md#approving-jobs).
- **A new IP address** does not need a new pairing: `runthere find` looks for the worker on the local network by its certificate, and `runthere address NAME new-ip` sets it.
- **A sleeping worker** can be woken with `runthere wake NAME --wait 60`, from a computer on its own network, if it is set up for Wake-on-LAN. [The steps](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep) depend on the system, and it often does not work over Wi-Fi.

## Several machines

Run `runthere serve` on each machine that should do work, then pair each from the client and give it a name:

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

Pairings are saved per computer, so each computer that sends work, such as each one an agent runs on, pairs with each worker itself, with `--name` for each. A code works once: `runthere code` on the worker gives a new one.

`runthere check` now shows one line for each, so you can pick. (This example comes from two workers on one test computer, so the figures match.)

```text
* laptop   free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
    Finished jobs can be removed after 7 days.
  desktop  free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
    Finished jobs can be removed after 7 days.
  here                                   Linux x86_64  4 CPUs, load 1.81  memory 15.1 GB free of 15.7 GB  GPU none detected  runthere 0.1.6
For the link speed, tools and upload size of one: runthere check --host NAME
```

```bash
runthere run --host desktop -- uname -n
```

Without `--host`, the default is used (marked `*`; change it with `runthere use desktop`). runthere never picks a machine for you. A machine can be a worker and a client at the same time.

## Use it from an AI agent

1. Pair every computer an agent runs on with each worker yourself, as above (`--name` names each worker). An agent should not handle codes or tokens.
2. On each computer where an agent runs, install the bundled instructions (a "skill"):

```bash
runthere agent install
```

3. Ask it to run something on a worker, for example by pasting this:

```text
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

The skill goes where Claude Code, Codex, Cursor and Gemini CLI look for skills; `runthere agent show` prints it for any other agent. For programs, `--json` gives one object with the outcome and the next command to run, and `--max-wait` returns before the agent's own command timeout. [Guide for agents](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md).

In Claude Code you can add the same skill as a plugin instead: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`. The `runthere` command is still installed separately.

An agent with MCP support can use runthere as tools instead: `claude mcp add runthere -- runthere mcp` ([other clients](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md#use-it-from-an-mcp-client)).

## Safety

- **A token lets its holder run any command on the worker, as your user.** That is the same power as an SSH login. Give one only to people and agents you would give that to.
- **There is no sandbox** unless you start the worker with `runthere serve --docker IMAGE`, and a container is not a guarantee either.
- **Keep the worker on a network you trust,** a VPN or an SSH tunnel. Do not open its port to the internet.
- **Results are code from another machine.** Look before you run what a job changed.
- **Take access back** on the worker: `runthere tokens` lists the tokens, `runthere revoke <token-id>` withdraws one. Access from pairing also ends by itself: after 30 days without use, and at the latest 180 days after pairing (`serve --no-renew` for a fixed 30 days).
- **See and control what runs** on the worker: `runthere worker status` shows who has access and what is running, `runthere worker pause` holds new work, `cancel` stops a job and `log` shows what happened. `worker clean` frees disk space and `worker reset` revokes everyone and deletes all job data; both ask first.
- **Stop sharing** with Ctrl+C in the terminal that runs `runthere serve`, or with `runthere worker stop`.
- **Nothing runs in the background unless you ask.** `runthere service install` keeps a worker running without a terminal, after a yes from you; `runthere service remove` takes it away.

[What is protected and what is not](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md). Report vulnerabilities as described in [SECURITY.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/SECURITY.md).

## Documentation

| Page | What it covers |
|---|---|
| [Getting started](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md) | Installing, pairing, results, long jobs, Docker, tunnels, uninstalling |
| [Troubleshooting](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md) | Error messages and what to do about them |
| [Command reference](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/reference.md) | Every command, option, exit code and environment variable |
| [AI agents](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/agents.md) | Setting up an agent and limiting what it can do |
| [Security model](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/security.md) | Protections, limits and what is stored where |
| [Examples](https://github.com/ApoorvSaxena0109/runthere/tree/main/examples) | Scripts to run: tests from a laptop, a long job, agent code in a container without network |

Wondering why not just SSH? [What runthere adds](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#why-not-just-ssh).

## Contributing and license

Bug reports and fixes are welcome: see [CONTRIBUTING.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CONTRIBUTING.md) and the [Code of Conduct](https://github.com/ApoorvSaxena0109/runthere/blob/main/CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](https://github.com/ApoorvSaxena0109/runthere/blob/main/CHANGELOG.md). If runthere saves you time, a star on GitHub helps others find it.

[![Contributors](https://contrib.rocks/image?repo=ApoorvSaxena0109/runthere)](https://github.com/ApoorvSaxena0109/runthere/graphs/contributors)

runthere is released under the [Apache License 2.0](https://github.com/ApoorvSaxena0109/runthere/blob/main/LICENSE). Its one direct dependency is [cryptography](https://github.com/pyca/cryptography), which your package manager installs.

<!-- mcp-name: io.github.ApoorvSaxena0109/runthere -->
