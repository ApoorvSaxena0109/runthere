# Getting started

The [quick start](../README.md#quick-start) gets one job running. This page explains the rest. To read the overview in another language, choose a language on the [website](https://apoorvsaxena0109.github.io/runthere/).

Two words are used throughout: the **worker** is the machine that does the work, the **client** is the machine you type on. One machine can be both.

## Contents

- [Before you start](#before-you-start)
- [Install](#install)
- [Windows](#windows)
- [Pair the machines](#pair-the-machines)
- [Connect with a token instead of a code](#connect-with-a-token-instead-of-a-code)
- [What is sent to the worker](#what-is-sent-to-the-worker)
- [Get results back](#get-results-back)
- [Long jobs](#long-jobs)
- [Run a Jupyter notebook](#run-a-jupyter-notebook)
- [Dependencies and large data](#dependencies-and-large-data)
- [Run jobs in Docker](#run-jobs-in-docker)
- [When the client cannot reach the worker](#when-the-client-cannot-reach-the-worker)
- [Several machines](#several-machines)
- [Keep the worker running](#keep-the-worker-running)
- [Stay in charge of the worker](#stay-in-charge-of-the-worker)
- [Take access back](#take-access-back)
- [Uninstall](#uninstall)
- [Why not just SSH?](#why-not-just-ssh)

## Before you start

- Python 3.9 or newer on both machines.
- The worker needs Linux or macOS. The client can be Linux, macOS or [Windows](#windows).
- The client must be able to open a TCP connection to the worker, on port 7722 by default. Two machines on the same network or the same VPN (such as Tailscale or WireGuard) usually can. Otherwise see [the SSH tunnel](#when-the-client-cannot-reach-the-worker).
- Optional, on the worker: Docker for isolation, and `nvidia-smi` for GPU reporting.

## Install

On both machines, use one of these. They install the latest release.

```bash
uv tool install runthere
```

```bash
pipx install runthere
```

```bash
brew install ApoorvSaxena0109/tap/runthere
```

On Linux, Homebrew itself needs a compiler for this: on Debian and Ubuntu, `sudo apt install build-essential`.

With uv already there, on Linux or macOS, one line installs the newest code from GitHub instead, without needing git. It saves the [install script](../install.sh) under its own name, where you can read it, and runs it:

```bash
curl -fsSLo runthere-install.sh https://raw.githubusercontent.com/ApoorvSaxena0109/runthere/main/install.sh && sh runthere-install.sh
```

The script runs `uv tool install` and nothing else that changes your machine: it does not install uv, start a worker, install a service or edit your shell's files. If uv is missing, it says where to get it and stops.

The newest code, which may not be released yet, also installs from the source archive:

```bash
uv tool install https://github.com/ApoorvSaxena0109/runthere/archive/refs/heads/main.tar.gz
```

```bash
pipx install https://github.com/ApoorvSaxena0109/runthere/archive/refs/heads/main.tar.gz
```

On Debian and Ubuntu, pipx comes from `sudo apt install pipx`; other systems are covered in [the pipx instructions](https://pipx.pypa.io/). uv has [its own installer](https://docs.astral.sh/uv/getting-started/installation/).

The [releases page](https://github.com/ApoorvSaxena0109/runthere/releases) has the wheel of each version, which `uv tool install` and `pipx install` also accept, as a downloaded file or as its address. The upgrade commands below do not move an install made from a wheel: move it to the latest release with `uv tool install --force runthere` or `pipx install --force runthere`.

**Update** to the latest release, on both machines, with the tool you installed with:

```bash
uv tool upgrade runthere
```

```bash
pipx upgrade runthere
```

```bash
brew upgrade runthere
```

Commands may still change between versions, so install the same code on both machines.

If you installed the agent instructions, run `runthere agent install` again on each machine where you used it. Upgrading the package leaves installed copies unchanged. Repeat `runthere agent install --project` from each project root and `runthere agent install --dir DIR` for each custom skills folder you used.

A worker that is already running keeps the old code until it is restarted. After upgrading the worker:

- If you started `runthere serve` in a terminal, stop it with Ctrl+C and start it again.
- If it runs as a [background service](#keep-the-worker-running) (`runthere service status` says), run `runthere service install` there again. It keeps the service's settings and asks before it restarts it.

Unfinished jobs are lost by the restart, so let them finish first. Then run `runthere check` on the client: it shows the version here and on the worker, and warns if they differ.

A background service that runthere 0.1.0 set up from a Homebrew install points at a folder that `brew upgrade` removes. After upgrading, run `runthere service install` there again.

## Windows

All client commands run natively on Windows in PowerShell, Command Prompt or Git Bash, including `cancel` to stop a job and `rm` to remove one. Windows itself cannot be the worker. To lend a Windows PC's compute, install runthere inside [WSL2](https://learn.microsoft.com/windows/wsl/install) and start the worker there.

For a worker inside WSL2:

- Keep the window that runs `runthere serve` open. WSL shuts down when no Windows program is using it, and a [background service does not keep it running](https://learn.microsoft.com/windows/wsl/systemd).
- From Windows on the same PC, pair with `runthere pair --ip 127.0.0.1`.
- Another computer cannot reach the address `serve` prints in WSL's default network mode. See [WSL networking](https://learn.microsoft.com/windows/wsl/networking) for mirrored mode or port forwarding.

With Python 3.9 or newer installed, in PowerShell or Command Prompt:

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
py -m pipx install runthere
```

Open a new terminal afterwards so that the `runthere` command is found. Windows PowerShell has no `&&`, so type the commands of the quick start one at a time.

The `echo` line in its third step does not make a usable script in Windows PowerShell 5.1 or Command Prompt. In PowerShell, type this for the third step:

```powershell
mkdir runthere-test
cd runthere-test
runthere run -- uname -n
Set-Content -Encoding ascii job.py 'print("made on the worker", file=open("result.txt", "w"))'
runthere run -o result.txt -- python3 job.py
type result.txt
```

In Command Prompt, create `job.py` in an editor instead of the `Set-Content` line, save it as UTF-8 with this in it, and run the other lines as they are:

```text
print("made on the worker", file=open("result.txt", "w"))
```

Your command runs on the worker, so write it for Linux or macOS:

- Paste a suggested command into PowerShell or Git Bash, whichever you ran runthere in. An argument holding `"`, `$`, a backtick, `%`, `!`, a doubled or a final backslash is quoted for Git Bash when `MSYSTEM` is set and for PowerShell otherwise. A PowerShell started from Git Bash inherits `MSYSTEM`, so run `Remove-Item Env:MSYSTEM` there first. Command Prompt does not read single quotes, so a suggestion that has them does not work there as printed.
- Windows PowerShell 5.1 loses double quotes inside a command, as in `-- sh -c 'echo "$HOME dir"'`. Use PowerShell 7 or Git Bash, or put the command in a `.sh` file and run `-- sh that-file.sh`.
- Git Bash rewrites an argument that starts with `/` into a Windows path, so `-- ls /etc/hostname` arrives as `C:/Program Files/Git/etc/hostname`. Put `MSYS_NO_PATHCONV=1` in front of the command to stop that.
- Use `/` in paths inside the command: `python3 src/train.py`. In `-o` and `pull`, either slash works.
- Save shell scripts as UTF-8 without a byte order mark, with LF line endings. Windows PowerShell 5.1 can write UTF-16 with `>`, which hides the first `#!` from the worker. With git, add `*.sh text eol=lf` to `.gitattributes`.
- Windows records no execute permission, so files that start with `#!` are uploaded as executable and other files are not.
- Your own `.runthereignore` patterns ignore letter case on Windows: `build/` also leaves out `Build/`.
- runthere 0.1.0 does not read a `.runthereignore` as Windows PowerShell 5.1 writes it with `>` or `>>`, and uploads what it lists. With that version, write the file with `Set-Content -Encoding ascii .runthereignore 'data/','secret.txt'` or in an editor saved as UTF-8.

A result whose name Windows cannot hold (such as `run:1.log` or `nul`), or that differs from another only in capitals, is not written, and runthere says which. The other files are downloaded.

When you pipe or redirect stdout or stderr on Windows, runthere writes its own text to that stream in UTF-8, even if `PYTHONIOENCODING` selects another encoding. The console keeps its encoding. Job output passes through as the worker sent it.

Without Developer Mode, Windows may not allow links: `agent install` then writes a copy of the skill for Claude Code instead of linking it.

## Pair the machines

On the worker:

```bash
runthere serve
```

On the client, with the address it printed:

```bash
runthere pair --ip 192.168.1.42
```

Type the pairing code when asked. Capital letters and the dash do not matter.

- The code works once, for 10 minutes, and is cancelled after 5 wrong attempts. For a new one, run `runthere code` on the worker.
- Pairing creates a token. The client saves it and does not show it; `runthere token` prints it when you need it elsewhere. It stays valid while you use it: it ends after 30 days without use, and at the latest 180 days after pairing. `serve --token-days N` and `--max-days N` change the two numbers, and `--no-renew` gives a fixed end date instead. The worker shows these terms with every pairing code, and `runthere check` on the client shows your dates.
- The worker is saved under its hostname. Choose a name with `--name`.
- `runthere pair` without `--ip` asks for the address too. If the worker listens on another port, add `--port`.

### Both ends at once, over SSH (experimental)

If you already log in to the worker with SSH, one command on the client does the steps above:

```bash
runthere setup user@192.168.1.42
```

It looks at the other machine, lists what it is going to do and waits for you to type `yes`. Then it installs runthere there if it is missing (that machine needs uv or pipx), offers the [background service](#keep-the-worker-running), which lists what it writes and asks you again, opens a pairing code over SSH and pairs with it. No code or token is shown.

On Linux, add `--boot` if the worker must keep running after you have logged out of it. With `--no-service` nothing is installed to run in the background: if `serve` is not already running there, start it yourself and pair as above.

## Connect with a token instead of a code

This suits a container, a CI-like set-up or an agent's environment. On the worker, while `runthere serve` runs:

```bash
runthere new-token --name my-agent --token-days 7
```

It prints an `rt_...` token once. On the client, either set it in the environment, which does not save the token:

```bash
export RUNTHERE_TOKEN="rt_..."
```

or save it, pasting the token when asked:

```bash
runthere login
```

The token contains the worker's address. `new-token` uses the address of the worker's main network connection; give another, such as a VPN address, with `--ip`.

## What is sent to the worker

`runthere run` sends the current folder, or the one given with `--dir`. It refuses your home folder, `/` and any folder that contains your home folder, unless the ignore rules leave the home folder out. After the first time, only contents the worker does not already hold are sent, and an interrupted upload continues on the next run.

Never sent:

- `.git`, `.hg`, `.svn`, `.jj`, `.DS_Store`, `node_modules`, `.venv`, `venv`
- Any subfolder containing a `pyvenv.cfg` file or a `conda-meta/` directory, whatever the environment is called
- caches: `__pycache__`, `*.pyc`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.ipynb_checkpoints`, `.direnv`, `.gradle`, `.terraform`
- files that usually hold secrets, in any capitals:
  - settings with secrets: `.env`, `.env.*`, `.envrc`, `.htpasswd`
  - keys and key stores: `*.pem`, `*.key`, `id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`, `*.p12`, `*.pfx`, `*.p8`, `*.ppk`, `*.jks`, `*.keystore`, `*.kdbx`, `.ssh`, `.gnupg`
  - cloud logins: `.aws`, `.config/gcloud`, `.boto`, `.s3cfg`, `.databrickscfg`, `.kube/config`, `kubeconfig`, `.docker/config.json`, `.dockercfg`, `.terraformrc`, `.terraform.d`, `.vault-token`
  - package, database and other logins: `.netrc`, `_netrc`, `.npmrc`, `.pypirc`, `.cargo/credentials`, `.cargo/credentials.toml`, `.gem/credentials`, `.pgpass`, `.my.cnf`, `.git-credentials`
- runthere's own `.runthere` folder and partial downloads (`*.runthere-part`)
- symbolic links and special files

Add your own patterns, one per line, to a file called `.runthereignore`, for example `data/` or `*.mp4`. A line that ends in `/` leaves out folders only. The built-in list is a safety net, not a secret scanner: a password in an ordinary source file is sent with it. Before anything is sent, `run` warns about other names that look like a secret, such as `credentials.json` or `prod.env`. `runthere run --dry-run` lists what would be sent and what is left out, without sending anything.

`.gitignore` is not read, because a job often needs files that Git ignores. If a large folder such as `target/` or `data/` goes along and the job does not need it, add it to `.runthereignore`: after a large upload, `run` names the largest ones.

The command runs in a new folder that holds exactly these files. It is run directly, not through a shell: for `&&`, pipes or variables, use `-- sh -c '...'`. Jobs get no keyboard input.

## Get results back

Files a job writes stay on the worker until you ask for them.

| You want | Type |
|---|---|
| One file or folder, when the job ends | `runthere run -o dist/ -- make release` |
| Everything the job added or changed, if it succeeds | `runthere run --changed -- make` |
| To see what a finished job changed | `runthere jobs <job-id>` |
| A file from an earlier job | `runthere pull <job-id> path/to/file` |

**Your work is not overwritten.** If a file differs locally from what the job started with, runthere keeps yours, says so, exits with 125 and prints a command that fetches the job's version into another folder. The one exception is a file that was not uploaded, because of your ignore rules, and that you name with `-o`: it is taken for an older result, replaced, and named on the screen. A file such as `.env` is kept even then. Files the job deleted are listed, never deleted locally. Dotfiles, agent instruction files such as `CLAUDE.md` and key files are written only when you name them, and nothing is ever written into `.git`. The [reference](reference.md#getting-results) has the exact rules.

Treat what comes back as code from another machine.

## Long jobs

For example, start an analysis and fetch its output folder when it is done:

```bash
runthere run --detach -o results/ -- python3 analyse.py
```

It prints a job ID. Come back with that ID and the same output folder:

```bash
runthere logs <job-id> --follow
```

```bash
runthere wait <job-id> -o results/
```

The [long analysis example](../examples/long-analysis/) includes a small CSV, a Python script that
writes `results/summary.json`, and a loopback test of both commands. If you keep running the same
project, use `--workspace` from its first run to keep the project folder on the worker. After the
first run, copy large input data to the worker's `$RUNTHERE_CACHE` from the job. After that, add
`data/` to `.runthereignore`; later runs skip the upload and can read the cached copy. A workspace
keeps the project folder, while `$RUNTHERE_CACHE` keeps data between jobs. See
[Dependencies and large data](#dependencies-and-large-data) for the worker cache.

Other things to know:

- `runthere jobs` lists your jobs, `runthere cancel <job-id>` stops one and `runthere rm <job-id>` deletes a finished one from the worker.
- A dropped connection does not stop a job. Ctrl+C in `runthere run` does.
- Running the same command on the same files while a job is unfinished attaches to it. `--new` starts another.
- One job runs at a time and others wait in a queue. `runthere serve --slots 2` runs two; `--no-queue` fails instead of waiting.
  Queues take turns between tokens and stay in submission order within each token.
- `--timeout SECONDS` stops a job that runs too long.
- `--tail N` shows only the last N lines of output, at the end.
- `--workspace` keeps the project's folder on the worker, so that a build continues from the last one. See [Keeping a workspace](reference.md#keeping-a-workspace).
- The worker deletes finished jobs after 7 days (`serve --keep-days`). Fetch what you need before then.

## Run a Jupyter notebook

You can execute a notebook on the worker with `jupyter nbconvert` and bring the executed copy back with `-o`:

```bash
runthere run -o out.ipynb -- jupyter nbconvert --to notebook --execute analysis.ipynb --output out.ipynb
```

Jupyter (`jupyter` / `nbconvert`) and the libraries the notebook imports (such as `numpy` or `pandas`) must be installed in the environment that `runthere serve` sees on the worker.

How you see a failing cell depends on whether you pass `--allow-errors`:

- **Without `--allow-errors` (default):** `nbconvert` stops at the first failing cell, prints the failing cell's traceback in the job output, exits with a non-zero exit code (which `runthere run` passes through), and does not write `out.ipynb`. Because `-o out.ipynb` was not produced, runthere reports that the output file is missing.
- **With `--allow-errors`:** `nbconvert` runs every cell to the end, writes `out.ipynb` with the error traceback embedded inside the failing cell's output, and exits `0`:

```bash
runthere run -o out.ipynb -- jupyter nbconvert --to notebook --execute --allow-errors analysis.ipynb --output out.ipynb
```

In this mode `runthere run` exits `0` and downloads `out.ipynb` so you can open it locally and inspect the failing cell. Because the exit code is `0` even when a cell raised an exception, do not rely on the exit code alone when using `--allow-errors` in scripts.

## Dependencies and large data

runthere installs nothing. A job uses the programs on the worker, found through the `PATH` that `runthere serve` was started with. So activate a virtual or conda environment on the worker **before** starting `serve`, or use Docker.

`$RUNTHERE_CACHE` is a folder on the worker that stays between your jobs. Keep datasets or environments there instead of sending them each time:

```bash
runthere run -- sh -c 'test -f "$RUNTHERE_CACHE/data.bin" || ./download.sh "$RUNTHERE_CACHE"; python3 train.py'
```

Jobs do not get the worker's other environment variables. Pass what a job needs with `--env NAME`, which copies `NAME` from your shell.

## Run jobs in Docker

By default a job runs as your user on the worker, as if you had typed it there. To run each job in a throwaway container:

```bash
runthere serve --docker python:3.12-slim
```

The container sees the job's project folder and your cache folder, and keeps network access unless you turn it off. The image's entrypoint applies, as with `docker run`. `runthere check` lists the tools inside the image once the image is on the worker.

To give jobs no network at all:

```bash
runthere serve --docker python:3.12-slim --docker-network none
```

The container then has only its own loopback interface, so a job cannot reach the internet, your local network or the worker's other services through it. It cannot download anything either: what it needs has to be in the image, the project or `/cache`. The worker itself still receives the project and sends the results back.

For GPU jobs, with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) installed:

```bash
runthere serve --docker pytorch/pytorch:latest --docker-gpus
```

### What a job sees inside the container

Each Docker job starts a fresh container, and the container is removed when the job ends, so anything written outside the two mounts below is lost:

- The uploaded project is mounted read-write at `/work`, and `/work` is the command's working directory, so relative paths behave as they do in the project root.
- Your cache folder is mounted read-write at `/cache`, and `RUNTHERE_CACHE` is set to `/cache`. Unlike the rest of the container filesystem, `/cache` persists between jobs.
- The command runs as the worker user's uid and gid, so it is root only if `runthere serve` itself runs as root, with all Linux capabilities dropped and `no-new-privileges` set. `HOME` is `/tmp`.
- runthere sets `RUNTHERE_JOB_ID`, `RUNTHERE_CACHE`, `HOME` and `PYTHONUNBUFFERED=1`. The worker's other environment variables are not copied in; pass what a job needs with `--env`, as in the example below. Variables baked into the image still apply unless `--env` overrides them.
- No ports are published, the Docker socket is not mounted, and no other host folders are mounted. Standard input is not attached, so a job cannot read interactive input.
- Memory and CPU limits apply when the worker was started with `--max-memory-mb` (which takes megabytes) or `--max-cpus`; see [the reference](reference.md).

Point a tool's own cache at `/cache` so downloads survive between jobs. For example, to keep Hugging Face downloads:

```bash
runthere run --env HF_HOME=/cache/huggingface -- python train.py
```

A container is containment, not a guarantee. See [the security model](security.md).

## When the client cannot reach the worker

A cloud or lab server usually cannot open a connection to a laptop behind a home router. If you can SSH **from the worker to the client machine**, let the worker open the path:

| Step | Where | Command |
|---|---|---|
| 1 | Worker, terminal A | `runthere serve --bind 127.0.0.1` |
| 2 | Worker, terminal B | `runthere tunnel you@server` |
| 3 | Client (the server) | `runthere pair --ip 127.0.0.1` |

`tunnel` runs `ssh -R`, so keys and jump hosts come from your `~/.ssh/config`. Keep it open and the worker awake. When it is closed, the client cannot reach the worker; jobs already there carry on, and `runthere wait` picks them up once the tunnel is back.

Two workers that tunnel into the same server need different ports. Give the second one `runthere serve --bind 127.0.0.1 --port 7723` and `runthere tunnel you@server --port 7723`, and pair with `--port 7723`.

With a VPN instead, run `runthere serve` as usual and pair with the worker's VPN address.

### With Tailscale

[Tailscale](https://tailscale.com) is the simplest way to connect two computers that are on different networks, such as a laptop at home and a machine at work. It is optional, and runthere does not need it where both computers share a network.

1. Install Tailscale on both computers and sign in to the same account on both. Without that, the two cannot see each other.
2. Run `runthere serve` on the worker. When Tailscale is running there, the banner shows one command that works from either network:

```text
runthere pair --ip 192.168.1.5,100.97.72.57
```

3. Run that command on the client. runthere tries the Tailscale address first if Tailscale runs on the client, and skips it if not. The first address that answers is used.

Tailscale only provides the route. Pairing still needs the code, and the worker is still known by its certificate, so another computer on your Tailscale network cannot use the worker without it. If your Tailscale network has access rules, they must allow TCP port 7722 to the worker.

If nothing answers, `pair` says why for each address. For example, a connection that is accepted but never answered usually means `runthere serve` was paused with Ctrl+Z; run `fg` in its window.

## Several machines

Pair each worker from the client and give it a name:

```bash
runthere pair --ip 192.168.1.42 --name laptop
runthere pair --ip 192.168.1.50 --name desktop
```

| To | Type |
|---|---|
| See all of them: free or busy, CPU, memory, GPU | `runthere check` |
| Compare one in detail, with link speed and upload size | `runthere check --host desktop` |
| Run on one | `runthere run --host desktop -- make` |
| Change the default | `runthere use desktop` |
| Give one another name | `runthere rename desktop workshop` |
| List what is saved | `runthere hosts` |

If a worker sleeps, `runthere wake NAME --wait 60` can wake it from a computer on its network, and `run --wake` does it first; see [The worker is asleep](troubleshooting.md#the-worker-is-asleep).

runthere never chooses a machine for you. A command that takes a job ID finds the right worker by itself on the client that submitted the job; `runthere jobs` lists the jobs of all workers.

## Keep the worker running

`runthere serve` runs until you press Ctrl+C or close its terminal; running jobs are then cancelled. To set the worker up once and leave it, run this there, after stopping any `serve` that is open:

```bash
runthere service install
```

It lists what it will write, the address it will listen on, who can reach it and how many tokens can run commands, and writes nothing until you type `yes`. It installs a systemd user service on Linux or a launch agent on macOS, never as root. No pairing code is left open: run `runthere code` when you want to pair a machine.

| Option | What it adds |
|---|---|
| `--boot` | Linux only: run from startup, with nobody logged in (turns on lingering for your account) |
| `--tunnel you@server` | Keep the SSH reverse tunnel open and reconnect it. Needs key login that works without typing anything |
| `--stay-awake` | Do not sleep while on mains power, even when idle |

```bash
runthere service status    # is it running, and will it survive a logout or restart?
runthere service remove    # stop it and delete its files; tokens and job files stay
```

What it cannot do: a closed lid, a flat battery, the desktop's own power settings or a person can still suspend the machine, and nothing can reach it then. Without `--stay-awake` an idle machine may also go to sleep. Without `--boot`, and always on macOS, it starts only once you log in. A machine that asks for a disk password at startup waits for someone to type it. After upgrading runthere, run `service install` again. It keeps the settings of the installed service, except those you give anew: `--no-boot`, `--no-tunnel`, `--no-stay-awake` and `--no-docker` turn one off, and `--reset` goes back to the defaults.

The service is new. Check `runthere service status` after the first restart and the first sleep of the worker.

Without the service, start `serve` under tmux to keep it going after the terminal closes. The worker keeps its certificate and tokens in `~/.runthere`, so after a restart paired clients still work, unless the worker's address changed. After a new address, run `runthere find` on the client, or `runthere address NAME new-ip`; there is no need to pair again.

## Stay in charge of the worker

The owner of the worker decides what happens on it. Run these there, in any terminal:

```bash
runthere worker status          # is it shared, is a pairing code open, who holds a token, what runs
runthere worker pause           # accept and start nothing new; running jobs carry on
runthere worker pause --now     # the same, and cancel the running jobs
runthere worker resume
runthere worker cancel <job-id> # or --all, or --token <token-id>
runthere worker approve         # let waiting jobs run, if you started it with --approve
runthere worker stop            # shut down without finding the window it runs in
runthere worker log             # pairings, jobs, cancellations, pauses
```

A pause lasts until you resume, also across restarts. With `runthere worker pause --for 2h` it also ends by itself after two hours. Jobs that are waiting stay waiting while `serve` runs; if it stops, they are marked lost. A client that asks for new work meanwhile is told that the owner has paused the worker.

To agree to each job before it runs, start the worker with `runthere serve --approve`. A job then waits until you look at it with `runthere worker approve`: see [Approving jobs](reference.md#approving-jobs).

These commands are for you, not a fence against the jobs. Without `--docker` a job runs as you and can undo a pause or edit the log.

## Take access back

On the client, forget a worker:

```bash
runthere forget laptop
```

That only deletes the client's copy of the token. To end the access, on the worker:

```bash
runthere tokens
```

```bash
runthere revoke <token-id>
```

Revoking refuses new requests and cancels that token's jobs. A computer that paired more than once has a token from each time; `runthere revoke <token-id> --same-client` revokes them together. `runthere revoke --all` withdraws every token and cancels a pairing code that has not been used.

Handing the worker to someone else? See the [worker handover checklist](worker-handover-checklist.md).

## Uninstall

Uninstalling on a client does not end its access: the tokens it was given stay valid on the workers until they expire, and one made with `--token-days 0` never does. So before you uninstall a client, on each worker it was paired with, run `runthere tokens`, find that computer's tokens and end each with `runthere revoke <token-id>`, or all that it paired with `runthere revoke <token-id> --same-client`. See [Take access back](#take-access-back).

1. If you installed the background service, run `runthere service remove` first: once runthere is gone, the command that removes it is gone too. Otherwise stop `runthere serve` with Ctrl+C. Uninstalling stops neither.
2. Remove the program with the tool you installed it with: `uv tool uninstall runthere`, `pipx uninstall runthere`, `brew uninstall runthere` for Homebrew, or `py -m pipx uninstall runthere` for pipx on Windows.
3. Delete `~/.runthere` on Linux or macOS, or `%USERPROFILE%\.runthere` on Windows. If you set `RUNTHERE_HOME`, delete that folder instead. It holds the keys, tokens, job files and caches.
4. If you installed the agent skill, delete `~/.agents/skills/runthere` and `~/.claude/skills/runthere` (under `CLAUDE_CONFIG_DIR` if you set it), and the same two folders in any project where you used `--project`.

## Why not just SSH?

A coding agent can use SSH too, once you have set up an SSH server and keys. It then has to work out what to copy, how long to wait and what to bring back. `rsync` can copy the files, but what to leave out and what to bring back without overwriting your edits is still yours to script. runthere does that in one command:

- the worker needs no SSH server;
- only changed files are sent, common secret files are left behind, and results do not overwrite what you edited meanwhile;
- jobs queue, and keep running if the connection drops;
- access is a token that expires and can be revoked, without editing `authorized_keys`;
- exit codes and JSON output that an agent can act on, and a return before the agent's own command timeout;
- on the worker you can watch, pause and cancel what it runs.

SSH remains the tool for an interactive shell. runthere adds no sandbox: without Docker, a token has the same power as an SSH login. It is not a cluster scheduler and does not split one computation across machines.

