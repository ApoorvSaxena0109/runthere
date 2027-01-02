# Command reference

Every command accepts `--help`. `runthere --version` prints the version, and `runthere` alone shows where to start.

New to runthere? Read [Getting started](getting-started.md) first.

This page follows the newest code. What your installed version may not do yet is listed under Unreleased in the [changelog](../CHANGELOG.md).

## Contents

- [Worker commands](#worker-commands)
- [Limits on jobs](#limits-on-jobs)
- [Client commands](#client-commands)
- [When a worker's address changes](#when-a-workers-address-changes)
- [Time limits](#time-limits)
- [Output for programs](#output-for-programs)
- [Exit codes](#exit-codes)
- [Environment variables](#environment-variables)
- [Files](#files)

## Worker commands

### `runthere serve`

Share this machine. Runs until Ctrl+C, SIGTERM, a closed terminal or `runthere worker stop`, then cancels running jobs. If killed outright, `serve` leaves jobs running until it restarts and stops them. A job that keeps writing output gets a broken pipe unless the worker was started with `--max-log-mb 0` (see the [security model](security.md)).

| Option | Default | Meaning |
|---|---|---|
| `--bind ADDRESS` | `0.0.0.0` | Address to listen on. `localhost` and `127.0.0.1` accept only local and tunnelled connections |
| `--port N` | `7722` | TCP port |
| `--slots N` | `1` | Jobs run at once; others queue. Queues take turns between tokens and stay FIFO within each token |
| `--docker IMAGE` | off | Run each job in a container from this image. The image's entrypoint applies, as with `docker run` |
| `--docker-gpus` | off | Give containers the GPUs |
| `--docker-network none` | Docker's default | Containers of jobs get no network. `none` is the only value, and it needs `--docker` |
| `--docker-shm-size SIZE` | Docker's default (normally 64 MiB) | Size of each container's `/dev/shm`, e.g. `512m` or `1g` (bytes if no unit). Needs `--docker`. Useful for jobs that share data through memory |
| `--max-upload-mb N` | `4096` | Largest project accepted, adding up the size of every file. Each token may keep twice this in uploaded files |
| `--keep-days N` | `7` | Delete finished jobs after this long |
| `--no-code` | off | Do not open pairing on start |
| `--stay-awake` | off | Do not sleep while on mains power, even when idle |
| `--no-keep-awake` | off | Leave sleep alone. By default the machine is kept from sleeping while a job or an upload is under way, on mains power |
| `--code-ttl SECONDS` | `600` | Lifetime of the pairing code, shown in minutes and any remaining seconds |
| `--token-days N` | `30` | A token issued by pairing ends after this many days without use; `0` means no expiry |
| `--max-days N` | `180` | However much it is used, that token ends this many days after pairing. With `--token-days` above this it keeps its `--token-days` date and is not renewed |
| `--no-renew` | off | Fixed end date: use does not extend the token |

The terminal shows when a job starts and when it finishes, including its final state, exit code and run time when available.

`serve` also takes the [limits on jobs](#limits-on-jobs).

One `serve` runs per `RUNTHERE_HOME`.

**Sleep.** No power setting is changed: `serve` holds a sleep lock only while it needs one, with `systemd-inhibit` on Linux and `caffeinate` on macOS, and the lock ends with `serve`. The `sleep` line it prints says what it could get. Where the system refuses to block suspend (an ssh session, for example), only idle sleep is held off. A closed lid, a flat battery, the desktop's own power settings or a person can still suspend the machine.

### `runthere code`

Open pairing again with a new code. Accepts `--code-ttl`, `--token-days`, `--max-days` and `--no-renew`. While `serve` is running on this machine, it also prints the address and the `pair` command to run on the other machine, as `serve` does; otherwise it says that `serve` is not running.

### `runthere new-token`

Create a token without pairing. The token alone is printed on stdout; it is shown once.

| Option | Default | Meaning |
|---|---|---|
| `--name TEXT` | | Label shown by `runthere tokens` |
| `--ip ADDRESS` | detected | Address the client will connect to. If `serve` is bound to one address, that address |
| `--port N` | the port `serve` last used | |
| `--token-days N` | `30` | Fixed lifetime, never renewed; `0` means no expiry |

### `runthere tokens`

List tokens: whether each is active or expired, when it was made, when it ends, how far use can renew it, how it was made (`pair` or `new-token`), when and from which address it was last used (recorded at most once an hour), and its label. When one computer has paired more than once, a `COMPUTER` column gives its tokens the same number.

`runthere tokens --json` puts the list in `data.tokens` in the [usual envelope](#output-for-programs). Each entry has `id`, `state`, `created`, `expires`, `renews_until`, `how`, `last_used`, `last_from`, `label` and `same_client` (the IDs of the other tokens paired by the same computer). Times are Unix seconds or `null`. The list is empty (`[]`) when there are no tokens. Secrets and their hashes are never included.

### `runthere revoke ID [ID ...]` / `runthere revoke --expired` / `runthere revoke --all`

Withdraw access at once. New requests are refused, and the token's queued and running jobs are cancelled. `--all` also cancels a pairing code that has not been used. `serve` deletes the token's cache within an hour.

Several IDs can be given at once. One that does not exist is reported, with exit code 125, and the others are revoked all the same.

`--expired` clears tokens that have ended from the list and leaves active ones alone. This also gives up the 30 days in which a computer that pairs again can take over the old cache (see [below](#pairing-again-from-the-same-computer)).

Pairing again does not revoke the earlier token. `runthere revoke ID --same-client` revokes `ID` and every other token paired by the same computer; `revoke ID` alone names the ones that are still active. A token from `new-token` is not tied to a computer, so it is only revoked by its own ID.

Expiry is gentler: an expired token is refused and its queued jobs are cancelled, but a job already running finishes.

### How long access lasts

A token from pairing is renewed by use: each request that it authenticates, a `check` included, moves its end to 30 days from then, never past 180 days after pairing (`--token-days`, `--max-days`, `--no-renew`). Nothing is renewed while the worker is paused. An expired or revoked token never comes back, and a token from `new-token` keeps its date. `run` and `check` warn when access ends within 7 days, or within 14 days of the latest possible date. To carry on after that, pair again (see below).

### Pairing again from the same computer

A client makes a random secret at its first pairing and keeps it in `identity.json`. While pairing it tells the worker a value derived from that secret and the worker's certificate, so a worker never learns the secret and what one worker is told is no use with another. The label plays no part.

A worker that has seen the value gives the new token the earlier one's `$RUNTHERE_CACHE`, uploaded files and jobs, and says so on both machines, so `jobs`, `logs` and `pull` still reach earlier results. For this, the cache of a paired token that ran out is kept for 30 days more.

Revoking wins. A revoked token is forgotten with its secret, so its jobs can no longer be reached and its cache is not handed on, unless another token of that computer still works and is using it: revoke all of them (`--same-client`, or `--all`) to be rid of it. A token from `new-token` or `login` carries nothing over.

### `runthere worker`

The owner's view of the worker, and the controls. These act on the files of the worker on this machine: nothing is sent over the network and no token is needed, so whoever can write the files of `RUNTHERE_HOME` can use them.

| Command | What it does |
|---|---|
| `runthere worker status` | Whether `serve` runs, whether it is paused, whether a pairing code is open (never the code), tokens (saying which are of the same computer), unfinished jobs with their commands, disk use, and a `Wake` line with the MAC addresses of its network cards (what a client is told when it pairs, for [`runthere wake`](#runthere-wake-name)). `--json` prints it in the [usual envelope](#output-for-programs), under `data` |
| `runthere worker pause` | Refuse new jobs and uploads, and start nothing that is waiting. `--now` also cancels the running jobs. The pause lasts until `resume`, also across restarts. Use `--for 2h` to resume automatically after two hours (`s`, `m`, `h` or `d`). `worker status` reports the end time, as `data.paused.until` in JSON. Pairing stays possible, and finished results can still be downloaded |
| `runthere worker resume` | Accept and start jobs again |
| `runthere worker cancel ID`, `--all` or `--token ID` | Cancel one job, every running and queued job, or every running and queued job from one token |
| `runthere worker approve`, `ID...` or `--all` | Let jobs run that wait for your yes. Only where `serve` was started with [`--approve`](#approving-jobs) |
| `runthere worker stop` | Shut `serve` down, cancelling what runs. Waits up to 30 seconds |
| `runthere worker log` | The last 40 events: pairings, codes opened with `runthere code` (never the codes themselves), jobs, successful client removals, cancellations, pauses, revocations. `--tail N` for more or fewer |
| `runthere worker clean` | Free disk space. Shows the sizes, then deletes on a typed `yes`: finished jobs with their results and output, job caches, [workspaces](#keeping-a-workspace) and uploaded files. `--keep-cache` leaves the caches and workspaces |
| `runthere worker reset` | Forget everyone: on a typed `yes`, stop `serve` (cancelling what runs), revoke every token, close pairing, make a new certificate, and delete all jobs, caches and uploads. Every computer has to pair again |

The `Serving` line shows the running worker's version when available. If it differs from the installed command's version, restart the worker to pick up the change.

`worker status` shows job and workspace bytes, cache bytes and stored-upload bytes for each token.
When tokens share a store because the same computer paired again, shared cache and uploads are
counted once. Time limits or unreadable records are called out as minimums in the notes.

`clean` leaves running and queued jobs alone, with the cache they use. While `serve` runs, it pauses the worker while it deletes and lifts that pause afterwards; a pause you set yourself stays. Results that were not downloaded are lost. `reset` keeps the event log, a pause and an installed background service; if that service restarts the worker at once, `reset` stops without deleting or revoking anything, and you remove the service first. Without a terminal, both need `--yes`.

`clean`, `reset`, `pause`, `resume` and `stop` refuse to run inside a runthere job. That prevents accidents only. Command lines in the log have what looks like a secret blanked; `--env` values and pairing codes are never written to it.

### `runthere service install`

Keep the worker running without a terminal: a systemd user service on Linux (`~/.config/systemd/user/runthere.service`, and `runthere-tunnel.service`), a launch agent on macOS (`~/Library/LaunchAgents/runthere.worker.plist`, and `runthere.tunnel.plist`). It is opt-in: no other command installs it. It lists what it will write and who can reach the worker, asks before writing anything, never runs as root, opens no pairing code, and undoes everything if the worker or the tunnel does not stay running.

| Option | Default | Meaning |
|---|---|---|
| `--boot` | off | Linux: run from startup and after logout (`loginctl enable-linger`) |
| `--tunnel USER@HOST` | none | Keep `ssh -R` to that server open; the worker then listens on `127.0.0.1`. Needs a key login that works without typing anything |
| `--stay-awake` | off | Do not sleep while on mains power |
| `--bind ADDRESS`, `--port N` | what `serve` last used | |
| `--no-boot`, `--no-tunnel`, `--no-stay-awake`, `--no-docker` | | Turn that setting of the installed service off |
| `--reset` | off | Use the defaults for every setting not given; the address and port stay as last used |
| `--slots N`, `--docker IMAGE`, `--docker-gpus`, `--docker-network none`, `--docker-shm-size SIZE` | as for `serve` | |
| [Limits on jobs](#limits-on-jobs) | as for `serve` | Written into the service file |
| `--yes` | off | Do not ask |

When the service is already installed, a setting that is not given stays as it is there; the defaults above are for a first install and for `--reset`. `--no-docker` discards the saved shared-memory size. `serve` options not listed here keep their defaults. The variables a job would inherit (such as `PATH`) are copied from your shell into the service file, leaving out names that look like secrets. On Linux, logs are in `journalctl --user -u runthere.service`; on macOS, in `server/service.log` under `RUNTHERE_HOME`, which is not rotated.

### `runthere service status`, `runthere service remove`

`status` says whether the service is installed and running, what it listens on and whether it survives a logout. It also shows the number of concurrent jobs, the job limits and, for Docker jobs, the image, network setting, GPU access and a specified shared-memory size recorded at installation.

`--json` includes `slots`, `limits`, `docker`, `docker_network`, `docker_gpus` and `docker_shm_size` in the [usual envelope](#output-for-programs). Missing settings are `null`. With an image set, a `null` network or shared-memory size uses Docker's default.

`remove` stops the service, deletes its files and turns lingering off if runthere turned it on. Tokens and job files are kept.

### `runthere tunnel user@server`

Forward port `--port` on the server's loopback address back to this machine, using `ssh -R`. Without `--port` it is the port `serve` last listened on here, or 7722 if it has not run. It needs the `ssh` command, and says so if that is missing. If nothing answers on `127.0.0.1` at that port it warns and starts anyway. On the server, use the IP `127.0.0.1`. Runs until Ctrl+C, or until the SSH connection drops: it does not reconnect, `service install --tunnel` does. SSH options such as keys and jump hosts come from your `~/.ssh/config`.

Two machines that tunnel into the same server need different ports: give the second one, for example, `runthere serve --bind 127.0.0.1 --port 7723` and `runthere tunnel user@server --port 7723`.

## Limits on jobs

The worker's owner sets these on `runthere serve` or `service install`. `serve` prints what is in force, and so do `runthere worker status` and, for the client, `runthere check`.

| Option | Default | Meaning |
|---|---|---|
| `--max-log-mb N` | `100` | Keep the first N MB of a job's output, and when the job ends its last 64 KB. The job runs on. `0` keeps everything |
| `--nice N` | `10` | Run jobs at this niceness (0 to 19), so that your own work comes first. `0` leaves priority alone |
| `--max-timeout SECONDS` | none | No job runs longer, whatever it asked for; it ends as `timeout` |
| `--max-job-disk-mb N` | none | Stop a job whose own folder, the uploaded files included, takes more than this |
| `--min-free-mb N` | `1024` | Below this much free space on the disk of `RUNTHERE_HOME`, stop the running jobs, start none and accept no project that would not leave it. `0` turns that off, but a new job is in any case taken only if 1024 MB would stay free beyond its project |
| `--max-memory-mb N` | none | Memory for one job, with all it starts, without swap |
| `--max-cpus N` | none | CPUs for one job, such as `2` or `0.5` |
| `--max-processes N` | `10000` with `--docker` | Processes and threads that one job may have at once, in its container. Starting one more fails inside the job. `0` turns that off. Needs `--docker` |
| `--approve` | off | Start a job only after you agreed to it on the worker. See [Approving jobs](#approving-jobs) |
| `--allow-battery` | off | Take new jobs on battery. Without it they are refused, and queued ones wait until mains power is back; running jobs carry on. A computer that does not say what powers it counts as on mains |

A job stopped or refused by a limit says so in its output. It never counts as succeeded: if it exits 0 while being stopped, its exit code is recorded as 125. Each limit counts per job: with `--slots 2`, two jobs may use twice as much.

**How they are enforced.**

- **Disk** limits are checked every few seconds (less often for very large folders), so a fast writer can overshoot before it is stopped. `--max-job-disk-mb` does not count `$RUNTHERE_CACHE`, stored uploads or anything written elsewhere. The free-space watch acts whatever filled the disk.
- **Priority** is niceness, and on Linux the niceness of the job's scheduler autogroup too. How much it helps depends on the system's scheduler. A container does not inherit it: with `--docker`, containers get a smaller CPU share (`--cpu-shares`) instead.
- **Memory, CPUs and processes with `--docker`** are passed to Docker as `--memory`, `--cpus` and `--pids-limit`. runthere does not check that your Docker can apply them, except that it leaves the usual process limit out where Docker says it has none.
- **Memory and CPUs without Docker** need Linux with systemd and cgroup v2: each job starts in a `systemd-run --user --scope`. `serve` tries it at startup, reads back what was set and **refuses to start** if the limit would not apply. Some systems (Ubuntu 22.04 with systemd 249, for one) do not hand the `cpu` controller to users, so `--max-cpus` is refused there until an administrator delegates it (`Delegate=` for `user@.service`). macOS has no way to do this: use `--docker`, or leave the limit out.
- **Without `--docker` none of this is a barrier** against a hostile job that runs. It runs as you, and can leave its scope, write elsewhere or restart the worker without limits.

### Approving jobs

With `runthere serve --approve` (or `service install --approve`), a paired computer can send jobs, and none of them starts until the worker's owner agrees to it, on the worker:

```bash
runthere worker approve            # shows each job that waits, and asks
runthere worker approve JOB_ID     # this one
runthere worker approve --all      # all that wait now
```

Without a job ID it shows who sent each job, its whole command, the folder with the files that were sent and the names of its `--env` variables, and takes `y` (run it), `n` (cancel it) or Enter (decide later). `serve` prints a line for each job that arrives, and `runthere worker status` counts those that wait.

- A yes is for one job, with the command and the files it arrived with. The same command sent again needs another yes. What the job does once it runs is not checked: look at the script it starts, in the folder that is shown.
- The client is told that the job waits for its owner. With `--json`, `job.waits_for` is `approval` while `job.state` is `queued`, and `run --max-wait` ends with exit code `75`, as for any job that is not finished. An agent that uses the MCP tools is told to ask its user.
- A waiting job takes no slot and does not keep the computer awake. Like every queued job, it is lost when the worker stops, and cancelled when its token is revoked.
- Without `--docker`, a job that you approved runs as you, and could approve others. Use both options for an agent you do not trust.
- To turn it off again, start `serve` without the option. For the service, `runthere service install --reset` and the options you want to keep.

## Client commands

Commands that talk to a worker accept `--host NAME` to choose a saved worker.
Set `RUNTHERE_HOST=gpu` to choose the saved worker `gpu` for a session without changing the default. An explicit `--host` wins. Suggested follow-up commands include the selected name so they also work in another shell on this machine.
Omit `--into` to use the default download folder. An empty value for either option stops the command before it contacts a worker or writes files.

### `runthere setup user@host`

Experimental. Sets up a worker from the client, over your own SSH login, and pairs with it. It needs a terminal and a typed `yes`, and refuses to run inside a runthere job; there is no `--yes`.

In order: it reads what is on the other machine; shows what it will do; installs runthere there with `uv tool install` or `pipx install` if it is not found (it installs neither of those two); runs `runthere service install` there, in a terminal and through your login shell (so that jobs get the `PATH` you have after logging in), if no worker is serving, so that the service's own summary and question apply; opens a pairing code there for two minutes; and pairs with it. A runthere already installed there is left as it is, and both versions are shown.

| Option | Meaning |
|---|---|
| `--name NAME` | What to call the saved worker (default: its hostname) |
| `--ip ADDRESS` | Address to reach the worker at. By default the host name `ssh -G` gives for the target, then the address the SSH connection arrived at |
| `--port`, `--boot`, `--docker IMAGE` | Passed to `service install`, when a service is installed. If the background service is already serving without what you ask for, `setup` installs it again; a `serve` started in a terminal cannot be changed, so `setup` stops |
| `--no-service` | Install no background service |
| `--source SPEC` | What `uv` or `pipx` installs there. Default: the latest release on PyPI (runthere 0.1.0 installs the newest code on GitHub; pass `--source runthere` there for the release). For the newest code, pass `--source git+https://github.com/ApoorvSaxena0109/runthere`, which needs git on that machine |

The port must be reachable from the client: SSH getting through does not mean that it is. On Windows the connection is not shared, so ssh may ask for a password several times.

### `runthere pair`

| Option | Meaning |
|---|---|
| `--ip ADDRESS` | Worker's address; prompted if omitted. Give several, separated by commas, and the first that answers is used, such as `192.168.1.5,100.97.72.57`. A Tailscale address (100.64.0.0/10, or a `.ts.net` name) is tried first where Tailscale is running on this computer, and skipped where it is not. If none answers, each address gets a line saying why |
| `--code CODE` | Pairing code; prompted if omitted. Arguments are visible to other users of the machine, so prefer the prompt, or pipe the code in |
| `--port N` | Default `7722` |
| `--name NAME` | Name for this worker; default is its hostname. Replaces a saved worker of that name, and says so if that one had another certificate: if it was another machine, its token stays valid until revoked there |

A saved worker is never replaced unasked. After `runthere worker reset`, `pair` without `--name` keeps the old entry and saves the new one under another name, such as `NAME-2`; it then says how to remove the old one. `pair --name NAME` replaces the old entry at once.

The worker also tells a client that pairs the MAC addresses of its physical network cards, which the client saves for [`runthere wake`](#runthere-wake-name). A worker from before that does not, and then `wake` needs `--mac`.

Saves the token and does not print it; `runthere token` prints it when you need it elsewhere (use `--host NAME` to select this worker explicitly).

### `runthere login [TOKEN]`

Save an existing token. Without an argument it prompts without echo, or reads a piped line. Prefer either of those to the argument, which stays in shell history and is visible to other users of the machine. Accepts `--name`.

### `runthere token`, `hosts`, `use NAME`, `rename OLD NEW`, `forget NAME`

Print the saved token; list saved workers (`*` marks the default, with the address tried first); change the default; give a saved worker another name; delete a saved worker. Renaming keeps the token, the addresses and the default setting, and this computer's jobs are found under the new name; a name that is already saved is refused. `RUNTHERE_HOST` and the `--worker` of `runthere mcp` do not follow: change them yourself. Forgetting the default worker reports which worker becomes the default or that none remains. Forgetting does not revoke the token on the worker. The token keeps the address it was made with, whatever is saved later.

### `runthere check`

If an installed runthere skill in the user or project skills directory differs from the
packaged version, `check` suggests the corresponding `runthere agent install` command.
With `--json`, each entry in `data.outdated_skills` has a `path` and an update `command`.

Workers report how many days they keep finished jobs. With `--json`, look for `data.there.keep_days` or each entry's `keep_days` in `data.workers`. Older workers omit this field. When you leave changed files on the worker, `run` and `wait` also show the cleanup policy.

Compare this machine with a worker, to decide where to run something. `runthere status` is the same command.

`--wake` and `--wake-wait SECONDS` wake the worker first if it does not answer, as for [`run`](#runthere-run-options----command-args). It needs one worker.

With one saved worker, with `RUNTHERE_TOKEN` or `RUNTHERE_HOST` set, or with `--host NAME`, it reports:

- **Both machines:** operating system, CPU count and load, memory, free disk, GPUs, power source and battery, and the versions of `python3`, `node`, `gcc`, `g++`, `clang`, `make`, `cmake`, `cargo`, `go`, `java`, `docker`, `nvcc`, `git`, `uv` and `ffmpeg`, whether `python3` can make a virtual environment, and the `torch`, `tensorflow`, `jax` and `numpy` installed for that `python3` (read from their metadata, not imported; packages installed with `pip --user` are not seen).
- **The worker:** whether its owner has paused it, running and queued jobs, slots and, with `serve --docker`, the image and whether its containers have no network. The tools listed are then those inside the image. `check` never fetches an image.
- **Your access:** when your token ends and how far use renews it, with a warning when that is close.
- **The link:** latency, and the speed of sending 4 MB.
- **The project in the current directory:** files, size, and how much of it the worker does not hold yet. Nothing is uploaded and no job is made. Skipped where `run` refuses the folder: a home or root directory, or one that contains your home directory.

With two or more saved workers and no `--host`, `RUNTHERE_HOST` or `RUNTHERE_TOKEN`, it asks all of them and prints one line for each, then one for this machine. Under a worker that runs jobs in Docker, a second line names the image. A worker that does not answer is shown as unreachable; the command fails only if none can be asked. With `--json`, each entry of `data.workers` has that worker's CPUs, load, memory, disk, GPUs, power and limits, but not its tools: use `--host NAME` for those. runthere never chooses a machine for you: pick one and pass `--host NAME`.

The worker finds its tool versions with its own copy of a short shell script, in the environment jobs get, and gives up after 20 seconds, keeping what it found.

### `runthere wake [NAME]`

Wake a sleeping worker with a Wake-on-LAN packet, then, with `--wait`, wait for it to answer. It works only if this computer is on the worker's own network and the worker is set to wake for it: see [The worker is asleep](troubleshooting.md#the-worker-is-asleep) for what that takes on each system, and for why it often does not work over Wi-Fi. A broadcast does not cross Tailscale or the internet; for a saved address that is a Tailscale address or is not on one of this computer's networks, `wake` says that the packet will most likely not arrive, and sends it anyway. runthere cannot tell whether a packet worked except by seeing the worker answer.

The packet is 6 bytes of `0xFF` and then the worker's MAC address 16 times, sent by UDP to ports 9 and 7. The MAC addresses are the ones the worker told this computer when it paired (the network cards listed by `runthere worker status` there). The broadcast addresses are worked out from the worker's saved address: the broadcast address of the local network that holds it, taken from this computer's own netmask, or a /24 guess if it is not on one, and `255.255.255.255`.

| Option | Meaning |
|---|---|
| `NAME` | Saved worker; default is the default one |
| `--mac AA:BB:CC:DD:EE:FF` | The worker's MAC address, instead of the saved ones. Needed when none is saved (a worker from before this existed, or one saved with `login`). Written with `:`, `-` or as `aabb.ccdd.eeff`. Repeatable. Without a saved worker it sends the packet, but cannot wait |
| `--broadcast ADDRESS` | IPv4 broadcast address to send to, such as `192.168.1.255`, instead of the ones worked out |
| `--wait SECONDS` | Then ask the worker for up to this long, every 2 seconds, until a TLS handshake completes at one of its saved addresses. Exit `0` if it answers and `69` if it does not, with the usual causes. Without it, `wake` says how to check later |
| `--json` | See [Output for programs](#output-for-programs). `data.wake` holds the MAC addresses, the broadcast addresses, the ports and, with `--wait`, `answered` |

`run` and `check` take `--wake`: if the worker does not answer, send the packet, wait up to 60 seconds (`--wake-wait SECONDS` changes that) for it to answer, then carry on. A worker with no saved MAC address is not woken, and the command fails as it would have. Without `--wake`, the message for an unreachable worker that has a saved MAC address adds `It may be asleep: runthere wake NAME --wait 60`. `check --wake` needs one worker: with several saved, name it with `--host`.

### `runthere run [options] -- command [args...]`

Send a project to the worker, run a command there and stream its output. Only file contents the worker does not already hold are uploaded, and an interrupted upload continues where it can on the next run. Each job starts in a new folder holding exactly the project's files, unless you ask for a [workspace](#keeping-a-workspace).

On a terminal, one line counts what is uploaded or downloaded. In a pipe or a log file, a plain line says how far it is every 15 seconds, once a transfer has taken 10 seconds; `--json` changes nothing about that, since those lines go to stderr. Processes that a job leaves running in the background are stopped when it ends, and its output says so.

Symbolic links and special files are not uploaded. Neither are `.git`, `.hg`, `.svn`, `node_modules`, virtual environments (including folders containing `pyvenv.cfg` or a `conda-meta/` directory), tool caches, common secret files or anything matching a line of `.runthereignore`. Each line is a shell-style pattern matched against a name or a path in the project; a leading `/` or `./` limits it to the top folder, and a final `/` limits it to folders. `**/` between two names also stands for no folder: `a/**/b` leaves out `a/b` too. On Windows, `\` works as `/`, and your own patterns ignore letter case (`build/` also matches `Build/`). On Linux and macOS, your own patterns are case-sensitive. Save the file as UTF-8; UTF-16 with a byte order mark is read too. A file that mixes the two, as after `>>` in Windows PowerShell 5.1 adds a line to a UTF-8 file, stops the upload with a message, and nothing is sent. So does a pattern line that is not valid UTF-8, such as one saved in an ANSI code page, on Windows and macOS: the message names the line. On Linux, where file names are bytes, it is matched byte for byte and a note says so. Lines starting with `!` do not bring files back. The built-in secret names, such as `.env` or `*.key`, are left out in any capitals; [What is sent to the worker](getting-started.md#what-is-sent-to-the-worker) lists them all. Names that look like a secret but are not on that list, such as `credentials.json`, are sent after a warning. One line after the upload names what these rules left out, up to 20 paths and a count of the rest, and after an upload of 100 MB or more another names the largest files and folders. runthere 0.1.0 reads fewer forms: with it, save `.runthereignore` as UTF-8, write paths with `/` and without a leading `./`, know that a final `/` also matches files and that `a/**/b` does not match `a/b`, and on macOS add a line for each secret file spelled in other capitals. The redundant skill link made by `agent install --project` is omitted silently when the original skill file is included in the upload.

On the client, an upload needs room in the temporary directory for the current batch and, when compression is used, a compressed copy. A single large file can occupy a batch on its own. If the temporary directory is full, set `TMPDIR` to a folder with more space before running the client.

If an unfinished job of yours has the same command, `--env` values, timeout and files, `run` attaches to it instead of starting a second one. Ctrl+C then only stops watching.

Otherwise Ctrl+C cancels the job. If it comes while the worker is still taking the job, `run` waits for the answer and then cancels the new job. A second Ctrl+C gives up and says that the job may have been created: look with `runthere jobs`. With `--json`, that reply has `exit_code` 130, `state` null, a `transfer` error and `runthere jobs --json` as `next`. With runthere 0.1.0, Ctrl+C at that moment can leave the job running without saying so: look with `runthere jobs`.

| Option | Meaning |
|---|---|
| `--dir PATH` | Project to upload; default is the current directory. A home or root directory is refused, and so is a folder that contains your home directory. If your home directory is inside the project, as in some containers and CI runners, leave it out with a line in `.runthereignore` such as `/.home/`; the message names the line |
| `--dry-run` | Only list what would be uploaded. See [Previewing the upload](#previewing-the-upload) |
| `-o`, `--output PATH` | File or folder to download when the job ends, relative to the project. Repeatable |
| `--changed` | Download everything the job added or modified, if it succeeds. See [Getting results](#getting-results) |
| `--env KEY=VALUE` | Set a variable for the job. `--env KEY` copies it from your shell, which keeps the value off the command line: use that for secrets. With `KEY=VALUE`, a note points out that other users can see the value if the name looks like that of a secret or the value is a URL with a password. With `serve --docker`, a value cannot contain a line break or exceed 64 KB. Repeatable |
| `--env-file FILE` | Read `KEY=VALUE` lines and bare `KEY` names from this local file; blank lines and lines starting with `#` are skipped. Values are taken literally, so quotes are kept, and `export` is not accepted. Bare names copy the value from your shell. Explicit `--env` values override the file. Specify one file; its path is resolved from the launch directory and kept in the suggested command if an upload must be resumed from another directory. The option does not exclude the file from project uploads: a file such as `prod.env` is still uploaded unless normal ignore rules exclude it (for example, `.env` files are ignored) |
| `--timeout SECONDS` | Stop the job after this long |
| `-d`, `--detach` | Submit, print the job ID and return. Fetch results later with `wait` or `pull` |
| `--no-queue` | Fail if the worker is busy instead of queueing. Checked before anything is uploaded |
| `--new` | Start another job even if the same one is unfinished |
| `--workspace` | Keep this project's folder on the worker from run to run. See [Keeping a workspace](#keeping-a-workspace) |
| `--tail N` | Do not stream the output; print its last N lines when the job ends. With `--json` they go into the object. No effect with `--detach` |
| `--max-wait SECONDS` | Return after this long with exit 75; the job continues. See [Time limits](#time-limits) |
| `--json` | See [Output for programs](#output-for-programs) |

`runthere -- command` is short for `runthere run -- command`, and options of `run` may come before the `--`: `runthere --max-wait 90 -- make`. If you include the explicit `run` subcommand, put it before its options. A program itself named `run` goes after the `--`.

While `run` or `wait` watches a queued job, it says so, and says when the worker is holding it because its owner paused it or because it is on battery. A worker that does not report this gets the plain message.

The job ID and the command that resumes it are printed on stderr as soon as the job exists. With two or more saved workers, the line with the job ID names the worker.

The command is run directly, not through a shell. For shell syntax use `-- sh -c '...'`. Standard error of the job is merged into standard output. Jobs receive no standard input.

`-o` paths are also downloaded when a job fails, if they exist. `--changed` then only lists what the job changed.

### Keeping a workspace

For builds that reuse what they made last time:

```bash
runthere run --workspace --tail 30 -- make
```

Runs of the same folder from the same client then use one folder on the worker, at the same path each time. Before a job, the files you changed are written into it, the ones you removed from the project are deleted from it (a file that is still there but that the ignore rules now exclude is not: the workspace keeps its copy, which is no longer treated as uploaded, and which `--changed` leaves alone until a job changes it; the worker is sent fingerprints of the excluded paths, not their names), and everything else that earlier jobs made stays. Folders that were uploaded and removed from the project are removed from the workspace only if still empty and not excluded by the ignore rules. A changed file gets the worker's time, so a build tool sees it as newer than what it built even if the two clocks differ. An unchanged one keeps its time, and so does a file that already holds your content, such as an output you downloaded. An uploaded file that a job changed or deleted is put back to your version, and counts as older than the files you have since changed. The exception is a file that a job made and that you have since only downloaded: when a later job changes it, the job's version stays, until you edit your copy.

- One such job at a time: a second one is refused while the first is unfinished (the same command on the same files attaches to it).
- The job's results are what is in the folder when it ends, so `--changed` and the count of changed files include what earlier runs left there.
- The files are held with the latest job. The next `--workspace` run takes them over, and the earlier job's results can then no longer be downloaded: fetch them first.
- The workspace stays past `serve --keep-days` for as long as your access or cache does. `runthere rm` of the latest job, `runthere worker clean` (without `--keep-cache`) and `worker reset` delete it, and the next run starts from your files alone.
- Ignored files such as `node_modules` or `.venv` are never uploaded, but a job can make them in the workspace and they stay.
- A build output that is already in your project when the workspace is new (before its first `--workspace` run, or after the workspace was deleted) counts as a file of yours: your copy is put back over what a job builds, and the build tool can then report it as up to date. Delete your copy if the job should make it. A worker with runthere 0.1.0 can do the same with any output you have downloaded: delete your copy before the next such run. After upgrading that worker, delete downloaded outputs once.

### `runthere wait JOB_ID`

Wait for a job to finish, print the last lines of its output and download results.

| Option | Default | Meaning |
|---|---|---|
| `--max-wait SECONDS` | no limit | Give up and exit 75 |
| `--tail N` | `40` (`100` with `--json`) | Lines of output to show; `0` for none |
| `-o PATH` | | File or folder to download; repeatable |
| `--changed` | | Download everything the job added or modified, if it succeeded |
| `--into DIR` | the job's project | Where to put downloads selected with `-o` or `--changed`. See [Which machine, which folder](#which-machine-which-folder) |

### `runthere jobs [JOB_ID]`

List jobs submitted with this token. The table includes the exit code and elapsed run time when available. With a job ID, show that job and the files it added, modified and deleted. With several saved workers and no `--host`, `RUNTHERE_HOST` or `RUNTHERE_TOKEN`, list the jobs of all of them; one that cannot be reached is named and skipped. If the same worker is saved under several names, each job is listed once, under the default name if that name returned the job. Jobs on different workers remain separate. `--json` for scripts. States: `uploading`, `queued`, `running`, `succeeded`, `failed`, `cancelled`, `timeout`, `lost` (the job was waiting when `serve` stopped, or the worker crashed or lost power before it ended). A job that is running when `serve` is stopped normally, as at a reboot, ends as `cancelled`.

Use `runthere jobs --here --state failed --state timeout -n 5` to see the five newest failures or timeouts from this folder. The filters work with the table and `--json`. Leave out the job ID when using them.

- Repeat `--state STATE` to include more than one state.
- `--here` matches the current folder exactly. It omits jobs this computer has no local record of.
- `-n N` selects the newest N matches across all selected workers, in chronological order. Use a positive number. This replaces the usual JSON limit of 20, even if some older jobs are still running. `data.jobs_total` counts all matches before the limit.

In `runthere jobs --json`, each entry in `data.jobs` has a `project` field. It gives the local folder the job was sent from, or `null` if this computer has no record of the job. When checking several saved workers, any worker that could not be reached is listed in `data.skipped_workers` as `{"name", "error"}`; if none of them answers, the command exits `125`.

### `runthere logs JOB_ID`

Print a job's output. `-f`, `--follow` streams until it ends; `--tail N` prints only the last lines, reading back at most 4 MB for them (and no longer than `--max-wait` on `run` and `wait`). A progress bar redrawn with carriage returns counts as one line. `--json` cannot be combined with `--follow`.

### `runthere pull JOB_ID [PATH...]`

Download files or folders from a finished job, or with `--changed` everything it added or modified, if it succeeded; from a job that did not, name the paths. `--into DIR` chooses the destination (default: the job's project). `--max-wait SECONDS` returns after that long with exit 75; the same `pull` again gets the rest (see [Time limits](#time-limits)).

### Getting results

`run`, `wait` and `pull` follow the same rules. If a named folder has no files to download, runthere says so instead of creating an empty folder at the destination. Only files the job added or modified are written, plus files you named that are missing locally. A file that differs locally is replaced only if:

- it is still what the job started from, or
- it is still what runthere last downloaded there, or
- you named that very file with `-o` or `pull`, the job created it, the destination is the folder the job was sent from, and your copy has not been changed, moved or unpacked there since. This is for results of earlier builds, such as an ignored `dist/`; runthere names each file it replaces this way. It never does it to a file that [usually holds secrets](getting-started.md#what-is-sent-to-the-worker), such as `.env`.

Otherwise it is a conflict: your file stays, runthere says so and prints a `pull --into` command that fetches the job's version into another folder. There is no option to force an overwrite. From a job that ended as `lost`, an empty file never replaces one that has content, since the worker may have lost power before the file reached its disk. Files the job deleted are listed and never deleted locally.

A local file that is already there keeps its own permissions. A change that a job makes only to permissions, such as `chmod +x`, is not listed or brought back.

- **Protected names.** Nothing is ever written into `.git`, `.hg` or `.svn`, or into a folder named `git~1` (the short form of `.git` in Windows file naming). Names are compared without regard to case or invisible formatting characters. Other names starting with a dot, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `AGENTS.override.md`, `GEMINI.md`, `AGENT.md`, `QWEN.md`, `opencode.json`, `opencode.jsonc`, `*.pem`, `*.key`, `id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`, `*.p12`, `*.pfx` and `*.ppk` are written only when the path you name is one of them or lies inside one. `--changed` and whole folders skip them; a whole folder says which.
- **Links.** A download never replaces a symbolic link or writes outside the destination. `--changed` does not write through a link at all. Links and special files that a job creates are not followed or downloaded: `--changed`, folder downloads and `jobs JOB_ID` name them, and asking for one with `-o` or `pull` fails with `not_found`. A worker with runthere 0.1.0 does not name them.
- **Unlisted items.** What the worker cannot list (permissions, or a name that cannot be sent) is not downloaded. runthere says so on stderr and counts it in `job.changes.unlisted`; the job's outcome and exit code are unchanged.
- **Limits of `--changed`.** If the job changed more than 1000 files or 200 MB, it downloads none of them and prints totals per folder; name what you need with `-o`. It refuses a home or root directory as destination, and any folder that contains your home directory. It does not list files that the built-in ignore rules cover, such as `node_modules`, `__pycache__` or `.env`.
- **Interrupted downloads** of files of 16 MB or more continue where they stopped when you run the command again. Every file is checked against its SHA-256 before it replaces anything.

### Which machine, which folder

The client remembers, for each job, the saved worker and the project folder it came from (in `~/.runthere/jobs/`), and for up to 90 days without use the SHA-256 of each file it uploaded, to check the worker's account of what a file held before the job. Records and uploaded hashes are pruned after 90 days without use; looking up a job refreshes its retention. `wait`, `logs`, `pull`, `cancel`, `rm` and `jobs JOB_ID` use that worker unless you give `--host` or set `RUNTHERE_HOST`, and `wait` and `pull` download into that folder unless you give `--into`. For a job this machine has no record of, they use the default worker and the current directory, and `--changed` requires `--into`.

### `runthere cancel JOB_ID...`, `runthere rm JOB_ID...`

Stop a job; delete a finished job and its files from the worker. `cancel` waits up to 10 seconds to see the job stop. If some files cannot be deleted, `rm` says so and keeps the job.

Give `cancel` several IDs to stop several jobs, or use `runthere cancel --all` to stop all your queued and running jobs on the chosen worker. Without `--host`, `RUNTHERE_HOST` or `RUNTHERE_TOKEN`, that is only the default worker, although `runthere jobs` lists all saved workers. Jobs of other people who use that worker are left alone. All jobs are asked to stop before the wait of up to 10 seconds begins, and if one request fails the others are still made and the command exits with 125. With several IDs or `--all`, `--json` reports four lists in `data`: `cancelled`, `finished` (IDs of jobs that had already finished, or did before the request reached them), `stopping` (IDs of jobs that were asked to stop but had not yet) and `failed` (with `id` and `message`). With one ID, `job` and `state` describe that job instead.

Give `rm` several IDs to remove multiple finished jobs. For example, `runthere rm ID1 ID2 ID3` tries all three and exits with an error if any removal fails. With multiple IDs, `--json` reports a list of removed IDs in `data.removed` and a list of failures with `id` and `message` in `data.failed`. With one ID, `data.removed` stays a string.

Use `runthere rm --finished` to remove every finished job on the chosen worker. Queued and running jobs are left alone. It reports the number removed; with `--json`, `data.removed` is the list of removed IDs and `data.failed` lists any failures. Without `--host`, `RUNTHERE_HOST` or `RUNTHERE_TOKEN`, only the default worker is cleaned, although `runthere jobs` lists all saved workers. Results you have not downloaded are lost, and removing the latest job of a retained workspace deletes the workspace.

### `runthere files`, `runthere files free`

`runthere files` shows what the worker keeps for your token: the uploaded files it holds for reuse (their count and size), your jobs with the size of each folder (the ten largest are listed, and a job that holds a [workspace](#keeping-a-workspace) is marked), and the free disk on the worker. With `--json`, `data.cache`, `data.jobs` (newest first, `bytes` is null for a folder too slow to measure) and `data.disk_free` hold the same.

`runthere files free --cache` deletes the uploaded files. The next run sends again what it needs, so it costs time and nothing else. It is refused while one of your jobs is not finished, because a queued job may still need them. `runthere files free --jobs` removes your finished jobs and their folders, as `runthere rm --finished` does, and a retained workspace goes with the job that holds it. Running and queued jobs are left alone. Give both options to do both. Only your own token's files are ever listed or deleted; the owner frees a whole worker with `runthere worker clean`.

### `runthere agent install`, `runthere agent show`

`show` prints the instructions for coding agents, a skill file. `show --short` prints a few lines for an instruction file, without the YAML front matter. `install` puts it where agents look for skills:

| Command | Writes |
|---|---|
| `runthere agent install` | `~/.agents/skills/runthere/SKILL.md`, the folder for Codex, Cursor and Gemini CLI, and makes `~/.claude/skills/runthere` (under `CLAUDE_CONFIG_DIR` if set) a link to it for Claude Code |
| `runthere agent install --project` | The same two folders under the current directory. Nothing is written if either would lead outside it |
| `runthere agent install --dir DIR` | One copy, `DIR/runthere/SKILL.md` |

If a link cannot be made, a copy is written instead; a folder already there is updated in place. Running it again updates the skill after an upgrade. No instruction file of yours, such as `CLAUDE.md` or `AGENTS.md`, is touched.

### `runthere mcp [--read-only] [--worker NAME]`

Serve runthere to a coding agent that speaks the Model Context Protocol, on standard input and standard output (one JSON-RPC message per line). It is started by the agent's client, not by hand; [Use it from an MCP client](agents.md#use-it-from-an-mcp-client) has the settings for Claude Code, Cursor and Codex. The tools are `runthere_workers`, `runthere_check`, `runthere_run`, `runthere_jobs`, `runthere_wait`, `runthere_logs`, `runthere_pull` and `runthere_cancel`. Each runs the matching command with `--json` and returns its reply, so the fields and exit codes are those of [Output for programs](#output-for-programs), with an `mcp` entry added. A call that ends with exit `75` while the job runs is not an error; `mcp.next_tool` gives the call that goes on.

`--read-only` leaves out `runthere_run`, `runthere_pull` and `runthere_cancel`, and the download options of `runthere_wait`. `--worker NAME` always uses that saved worker. `runthere_run` waits at most 60 seconds unless `max_wait` says otherwise. Values that start with `-` are refused, input the tool does not take is refused with a message, and the job's command comes after `--`.

## When a worker's address changes

A worker is recognised by its certificate, not its address. For each saved worker the client keeps a list of addresses. When the first does not answer, or answers with another certificate, the next is tried, and the one that works goes to the front. Nothing but the TLS handshake happens at an address until the certificate there matches the one in the token. With more than one address, each gets up to 5 seconds (15 with only one).

Pairing saves the address you gave, and `<hostname>.local` as a spare, unless you paired through a tunnel (`127.0.0.1`). Whether a `.local` name resolves depends on the network and on both systems.

### `runthere address NAME [ADDRESS...]`

Without addresses, print the saved ones, the first tried first. With addresses (`host` or `host:port`; the port is the token's if left out), replace the list with them. Each is checked at once: one that does not answer is saved all the same, and if a different machine answers at one of them, nothing is saved. `--reset` goes back to the address the token was made with and its `.local` name.

### `runthere find [NAME]`

Look for a worker whose address you do not know. The saved addresses are tried first. Then every address of the /24 network around this computer, and around the saved IPv4 addresses, gets a TLS handshake on the saved port; the one that shows the worker's certificate is saved. It searches private networks only (`10.*`, `172.16-31.*`, `192.168.*`, `169.254.*`), and only when you run it: no other command searches.

If a saved address answers with a different certificate and no matching worker is found, `find` says so. If the worker was reset, pair again with `runthere pair --name NAME` to replace the saved entry.

| Option | Meaning |
|---|---|
| `--network CIDR` | Search this private network instead, /22 or smaller; repeatable. The saved addresses are then not tried first |
| `--port N` | Port to search on; default is the saved one |

Some networks do not allow such searches: on a network that is not yours, ask first. A worker that listens only on `127.0.0.1` (a tunnel) cannot be found this way.

### Previewing the upload

`runthere run --dry-run` lists the files that `run` would send, with their sizes, largest first, and a total. Below them it lists what the ignore rules excluded (a folder ends with `/`) and the links and special files that are left out. Nothing is sent and no job is made: no worker is contacted, so it works before pairing, and a command after `--` is not needed. It reads the folder of `--dir`, applies the same ignore rules and refuses the same folders as `run`. It lists the whole project, also the files a worker already holds.

With `--json`, `data.project` has `dir`, the number of `files` and the `left_out` and `skipped` lists, `data.files` lists `{"path", "bytes"}`, largest first and at most 50 (`data.files_total` has the full count), and `data.bytes` is the size of them all. `state` is `not_submitted` and `next` is null.

## Time limits

`--max-wait` on `run`, `wait` and `pull` is a budget for the whole command, counted from its start: reading and uploading the project, waiting for the job and downloading results. When it runs out, the command exits 75 and can be run again to get further (except in the case below): `wait` for a job that exists, the same `run` if it ran out during the upload, or the same `pull`. If nothing at all got further, for example because one file is too large to send in that time, it exits 125 with a `transfer` error instead, so that a loop cannot go on for ever.

If it runs out while the worker is taking the job (the request is sent and not yet answered), `run` also exits 125 with a `transfer` error: `state` is null, the job may have been created and `next` is `runthere jobs --json`. Look there before running the command again. runthere 0.1.0 reports `not_submitted` at that moment although the job may exist.

It can be exceeded by a few seconds: a request already under way gets at least 3 seconds (10 when the job is being submitted), a download at least 5, and reading one very large file is not interrupted.

## Output for programs

In `run --json`, `data.project.left_out` lists paths excluded by ignore rules and `data.project.skipped` lists links and special files omitted from the upload. Each list shows at most 50 entries. Read `data.project.left_out_total` and `data.project.skipped_total` for the full counts.

`check`, `run`, `wait`, `jobs`, `logs`, `pull`, `cancel`, `rm`, `files`, `hosts`, `agent install`, `agent show`, `tokens`, `worker status` and `service status` accept `--json`. stdout then carries exactly one JSON object, also when the command line is wrong; messages for people stay on stderr. `run --json` does not stream the job's output.

| Field | Meaning |
|---|---|
| `ok` | Whether `exit_code` is 0 |
| `command` | The command, such as `run` (`status` reports `check`) |
| `state` | `not_submitted`, `uploading`, `queued`, `running`, `succeeded`, `failed`, `cancelled`, `timeout`, `lost` or null. From `run` it is null when the worker did not answer and the job may have been created; the message says so |
| `exit_code` | runthere's exit code. A job can exit with the same numbers, so read `state` |
| `job` | `id`, `command`, `state`, `exit_code` (the job's own, negative when killed by a signal, e.g. `job.exit_code` is -9 while runthere exits with 137), `changes` (counts, with `unlisted` when some items could not be listed), `created`, `started`, `finished`, and from `run` and `wait` also `worker` (the saved worker's name; null for a token that is not saved); or null |
| `output_tail` | The end of the output: at most 10 lines and 2 KB while running, and 100 lines and 16 KB when finished (64 KB if `--tail` asks for more than 100 lines). A line cut off where the last 64 KB begin is left out, unless it is the only one. Of a line redrawn with a carriage return only the last drawing is kept; terminal colour codes are removed |
| `downloaded`, `conflicts`, `skipped` | Paths written; paths left alone, as `{"path", "reason"}`. Each list holds at most 50 and has a `_total` |
| `unchanged_total` | Files that needed no writing |
| `data` | What the command looked up: `here`, `there`, `link` and `project`, or `workers` (`check`); `jobs`, all unfinished jobs plus the newest finished jobs that fit within 20 entries (`--state` and `--here` filter first, and `-n` replaces this rule), and `skipped_workers` (`{"name", "error"}`) when any worker could not be reached (`jobs`); `files`, `deleted` and, when there are any, `links` (`jobs JOB_ID`); `hosts`; `removed` (`rm`); `installed` or `skill` (`agent`); `project` (`dir` and `files`: the folder `run` sent) and `attached` (whether `run` joined an existing unfinished job with the same command and files); `into`, `replaced`, `deleted`, `recased`, `listed`, `unmatched`, `unreadable`, `links` and `no_files` (downloads); `serving`, `paused`, `pairing`, `tokens`, `jobs`, `disk`, `server`, `service` and `notes` among others (`worker status`). `check` puts your access at `there.token` (`expires`, `hard_expires`, `warning`), and `run` puts it at `token` when there is a warning. Other lists are capped at 50 and have a `_total` |
| `error` | `{"type", "message"}` or null |
| `next` | One command to run, or null |

Error types: `usage`, `unreachable`, `auth` (no token, or it was refused), `certificate`, `busy` (also: the worker's owner has paused it, or it is on battery), `not_found`, `conflict`, `too_large`, `transfer` and `internal`.

**`next`.** Run it, and what it returns, until it is null; this comes to an end once the job does. Note `ok`, `error`, `conflicts` and `skipped` of a `run`, `wait` or `pull` reply first: a `jobs`, `logs` or `check` reply only adds detail and does not repeat them. It is `wait` while a job is unfinished (or the same `run` if the time ran out during the upload, and the same `pull` if it ran out during a `pull`; once `run --detach` has submitted the job it is null, so pick the job up with `runthere wait JOB_ID --json --max-wait 90`), `logs --tail 200` after a failed job whose output was cut, `jobs JOB_ID` after a conflict, a skipped file, a path that was not there (unless the job did not succeed and changed nothing) or too many changes, and `check` when the worker cannot be reached, refuses the token or a transfer got no further. A `transfer` error after which a job may have been created leads to `jobs` instead. When waiting loses the worker, `error.message` ends with the `runthere wait` command that resumes. A `check` never suggests anything. `next` never cancels or removes a job, and never adds `--new` or `--follow`.

## Exit codes

| Code | Meaning |
|---|---|
| job's own | `run`, `wait` and `logs --follow` pass it through |
| `0` | Success |
| `2` | The command line could not be parsed |
| `69` | `wake --wait`: the packet was sent and the worker did not answer in time |
| `75` | `--max-wait` elapsed; the job is still running, or the upload or download is not finished |
| `124` | The job hit its `--timeout`, or the worker's `--max-timeout` |
| `125` | runthere failed or refused the command: usage (`error.type` is `usage` with `--json`), network, token, upload or download |
| `127` | The command could not be started on the worker |
| `130` | Cancelled or interrupted |
| `128 + N` | The job was killed by signal N |
| `141` | Output pipe closed, for example by `head` |

If a job succeeds but a download is incomplete (a conflict, an `-o` path that matches nothing, too much for `--changed`, or a failed transfer), `run` and `wait` exit `125`. A job that failed keeps its own exit code; one that a limit stopped while it exited 0 gives `125`.

## Environment variables

On the client:

| Variable | Meaning |
|---|---|
| `RUNTHERE_HOST` | Saved worker name for commands that accept `--host`. An explicit `--host` wins. Either choice ignores `RUNTHERE_TOKEN` and `RUNTHERE_ADDRESS`. An unknown name is an error. An empty variable is treated as unset. |
| `RUNTHERE_TOKEN` | Token to use instead of the saved default when neither `--host` nor `RUNTHERE_HOST` selects a worker |
| `RUNTHERE_ADDRESS` | `host:port` override for the default worker or `RUNTHERE_TOKEN`; the only address tried. As with `pair --ip` and `address`, a pasted `http://` or `https://` prefix and trailing slash are ignored. Use a hostname or IPv4 address without a username or path. The port is required here. Ignored with `--host` or `RUNTHERE_HOST`. When a saved worker cannot be reached there, or shows another certificate, the error says the variable replaced its address. When this override applies, suggested commands leave out `--host` for the default worker, so that it still applies. To change a saved address for good, use `runthere address` |
| `RUNTHERE_HOME` | Where runthere keeps its files. Relative paths start in the launch directory. Default `~/.runthere` |

Inside every job:

| Variable | Meaning |
|---|---|
| `RUNTHERE_JOB_ID` | The job's ID |
| `RUNTHERE_CACHE` | A folder that persists between jobs of the same token, and [across pairing again](#pairing-again-from-the-same-computer) |
| `PYTHONUNBUFFERED` | `1`, so output streams promptly |

Without Docker, jobs also inherit a short list from the environment of `runthere serve`: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `TMPDIR`, `TZ`, `LD_LIBRARY_PATH`, `VIRTUAL_ENV`, `HF_HOME`, `NVIDIA_VISIBLE_DEVICES`, `NVIDIA_DRIVER_CAPABILITIES`, and variables beginning `LC_`, `CUDA_`, `CONDA_` or `XDG_` unless the name contains `KEY`, `TOKEN`, `SECRET`, `PASSW`, `CREDENTIAL` or `COOKIE`. Anything else must be passed with `--env`.

## Files

| Path under `RUNTHERE_HOME` | Contents |
|---|---|
| `hosts.json` | Saved workers, their tokens and addresses, readable only by you |
| `identity.json` | On the client, the secret that lets a worker know this computer again |
| `jobs/` | On the client, for each job the saved worker and project folder, plus the uploaded file hashes; unused records and hashes are pruned after 90 days |
| `server/` | The worker's certificate and key, token hashes, uploaded files, job files, workspaces and caches |
| `server/events.log` | The worker's event log, shown by `runthere worker log`; readable only by you. At 1 MB it becomes `events.log.1`, replacing the last one |
| `server/service.json` | What `service install` set up |
| `server/control/`, `server/running.json` | The owner's requests to a running `serve`, and what it says about itself |
| `cache/` | On the client, hashes of project files, so unchanged ones are not read again; unused files are pruned after 90 days. Safe to delete |
