# Troubleshooting

Messages from runthere start with `runthere:`. Find yours below. `runthere check` is a good first test: it asks the worker and reports what goes wrong.

## Contents

- [Installing](#installing)
- [Setting up a worker](#setting-up-a-worker)
- [Starting the worker](#starting-the-worker)
- [Pairing](#pairing)
- [Connecting](#connecting)
- [The worker is asleep](#the-worker-is-asleep)
- [Running jobs](#running-jobs)
- [Getting results](#getting-results)
- [Exit codes](#exit-codes)
- [Reporting a problem](#reporting-a-problem)

## Installing

| Problem | What to do |
|---|---|
| `runthere: command not found` | Run `uv tool update-shell` or `pipx ensurepath`, then open a new terminal. |
| `pip` says `externally-managed-environment` | Your system Python does not take packages from `pip`. Use `uv tool install` or `pipx install`, as in [Install](getting-started.md#install). |

## Setting up a worker

`runthere setup USER@HOST` installs runthere on the other machine over SSH and pairs it. If it stops, check the message from the remote machine before trying again.

| Message | What to do |
|---|---|
| `USER@HOST has neither uv nor pipx` | Install `uv` or `pipx` on the worker, then run `runthere setup USER@HOST` again. |
| `USER@HOST gave no pairing code` | Read the remote output included after the message. It should explain why `runthere code` could not start; fix that on the worker, then retry setup. |

## Starting the worker

| Message | What to do |
|---|---|
| `` `runthere serve` is already running on this machine `` | Use the one that is running. For a new pairing code, run `runthere code`. |
| `cannot listen on ...: Address already in use` | Another program has the port. Start with `runthere serve --port 7723`, and pair with `--port 7723`. |
| `` `runthere serve` is for the worker, and the worker needs Linux or macOS `` | Windows can only be the client. Run the worker inside WSL2. See [Windows](getting-started.md#windows). |
| `No network address was found` | The machine is not on a network. Connect it and start `serve` again. |
| `--docker was given but the docker command is not installed` | Install Docker on the worker, or leave out `--docker`. |
| `the ... did not stay running, so the install was undone` | Read the last messages printed after the error. If they mention a port already in use, stop the other worker or tunnel, or install with another `--port`. Otherwise fix the reported startup problem and run `runthere service install` again. |

## Pairing

| Message | What to do |
|---|---|
| `no active pairing code` | A code works once, for 10 minutes. Run `runthere code` on the worker. |
| `wrong pairing code` | Check the code on the worker's screen and run `runthere pair` again. |
| `too many wrong attempts` | The code is cancelled after 5. Run `runthere code` on the worker. |
| `no terminal input` | `pair` asks questions, so run it in your own terminal. An agent should ask you to do this. |
| `this machine is not paired with another one yet` | Run `runthere serve` on the worker, then the `runthere pair` command it prints on this machine. |

## Connecting

**`cannot reach 192.168.1.42:7722`.** Check in this order:

1. Is `runthere serve` still running on the worker? Is the worker awake? If it may be asleep, see [The worker is asleep](#the-worker-is-asleep).
2. Does the worker's firewall allow the port? With ufw: `sudo ufw allow 7722/tcp`. With firewalld, as on Fedora and RHEL: `sudo firewall-cmd --permanent --add-port=7722/tcp`, then `sudo firewall-cmd --reload`.
3. Are both machines on the same network or VPN? Some guest and campus networks block machines from reaching each other. Then use a VPN or the [SSH tunnel](getting-started.md#when-the-client-cannot-reach-the-worker).
4. Did the worker's address change? On the client, `runthere find NAME` looks for it on the local network. Or read the address that `runthere serve` or `runthere code` shows there, and run `runthere address NAME new-ip` on the client. There is no need to pair again. See [When a worker's address changes](reference.md#when-a-workers-address-changes).
5. Does `serve` show several addresses? Try another one.

**`took the connection and closed it without an answer`, or `something went wrong on the worker`.** The network is fine: the request failed inside the worker. The line that `runthere serve` printed at that moment, `request failed: ...`, says why. For a background service, `runthere service status` says where its log is.

`RUNTHERE_ADDRESS` applies to the default worker only, and not to commands with `--host`.

| Message | What to do |
|---|---|
| `this computer has no private network address to search from` | Connect this computer to the worker's network, or give the network explicitly with `runthere find NAME --network NETWORK`. |
| `a different certificate answers at saved address` | Find out why first: the worker was reset, another machine now has that address, or someone is intercepting the connection. If it was reset, pair again with `runthere pair --name NAME` to replace the saved entry. |
| `'NAME' was not found` | Check that `runthere serve` is running and listens on the network rather than only `127.0.0.1`, and that the worker's firewall allows the port. If the worker is on another network, give `--network`, or set its address with `runthere address NAME ADDRESS`. |
| `the worker's certificate does not match the token` | Another worker now answers at that address, its owner ran `runthere worker reset` (then pair again), or someone is intercepting the connection. Nothing was sent. Find out which before you pair again. For a saved worker, the message gives the command that replaces its entry, `runthere pair --name NAME`. |
| `token is invalid, expired or revoked` | A token from pairing ends after 30 days without use, and at the latest 180 days after pairing; one from `new-token` ends on its date. Pair again, or create a new token on the worker. If the message says the token is from `RUNTHERE_TOKEN`, unset that variable to use a saved worker, or set a new token in it: `pair`, `login` and `setup` do not replace it. |
| `access to this worker ends ...` | A warning, not an error. Download the results you need, then pair again: `runthere code` on the worker, `runthere pair` on the client. |
| `the token is damaged` or `not a runthere token` | Copy the whole token, starting with `rt_`. |
| `tunnel` ends at once with an error from ssh about forwarding | The port is taken on the other machine, perhaps by another tunnel. Use another port on both: `serve --bind 127.0.0.1 --port 7723` and `tunnel --port 7723`. |

## The worker is asleep

A laptop that sleeps, or switches to battery, stops answering, and `cannot reach` does not say why. If a saved worker has a wake address, the message adds `It may be asleep: runthere wake NAME --wait 60`. That command sends a Wake-on-LAN packet: a small UDP message that a network card can be set to listen for while its computer sleeps. runthere cannot know whether it worked. The only sign is that the worker answers afterwards, which is why `--wait` exists.

```bash
runthere wake NAME --wait 60
runthere run --wake -- make
```

What decides whether it works:

- **The packet must start on the worker's own network.** It is a broadcast, and a broadcast does not cross Tailscale, a VPN or the internet. From a computer on another network, `runthere wake` says that it will most likely not arrive, and sends it anyway. Run it from a computer on the worker's network instead (a second machine at home, a Raspberry Pi); there, the worker can be saved by pairing, or named with `runthere wake --mac AA:BB:CC:DD:EE:FF`.
- **The worker must be set to listen for it.** That is usually possible for wired Ethernet only. Wi-Fi Wake-on-LAN is unreliable on most computers.
- **A worker on battery wakes, but takes no jobs.** runthere starts no new job on battery (`serve --allow-battery` changes that), so wake the worker and plug it in.
- **It must be able to serve again once awake.** `runthere serve` or the [background service](getting-started.md#keep-the-worker-running) has to be running, and the worker may come back at another address: `runthere find NAME`.

Where to find the worker's MAC address: `runthere worker status` on the worker has a `Wake` line with the addresses of its network cards, and they are saved on the client when it pairs. A worker paired before this was added has none: run `runthere pair --name NAME` again, or give one with `--mac`. On the worker, the system also shows it: macOS System Settings, Network, the connection, Details, Hardware; Linux `ip link`; the line after `link/ether`.

### macOS

Open System Settings, then Battery (on a desktop Mac, Energy), then Options, and turn on **Wake for network access**. Ethernet is far more likely to work than Wi-Fi. On Apple silicon, and on laptops generally, the option may apply only while the charger is connected, and how a sleeping Mac answers a magic packet is up to the system: runthere has not been tried against a sleeping Mac, so test it with `runthere wake NAME --wait 60` while the Mac is asleep and plugged in, before you rely on it. If it fails, keep the Mac awake instead: `runthere serve --stay-awake`, plugged in, with the lid open (a closed lid sleeps it).

### Windows

A Windows computer cannot be a worker (WSL included), so there is nothing to wake. Windows can send the packet: install runthere there, pair, and run `runthere wake NAME --wait 60` while on the worker's network.

### Linux

Check that the card can wake the computer, where `eth0` is its name in `ip link`:

```bash
sudo ethtool eth0 | grep Wake-on
```

`Wake-on: g` means it wakes on a magic packet. `d` means it does not. Turn it on:

```bash
sudo ethtool -s eth0 wol g
```

That lasts until the next boot. To keep it, add the line to what your system runs at start: with NetworkManager, `nmcli connection modify "Wired connection 1" 802-3-ethernet.wake-on-lan magic`; with systemd-networkd, `WakeOnLan=magic` under `[Link]` in the interface's `.link` file. On a PC the BIOS or UEFI setup also has a switch, often called Wake on LAN or Power On By PCI-E, that has to be on. Suspend to RAM wakes more often than hibernation.

## Running jobs

| Message | What to do |
|---|---|
| `'python' was not found on the worker (try python3)` | Write `python3`. |
| `'...' was not found on the worker` | The program is not on the worker, or not on the `PATH` that `runthere serve` was started with. Install it there, or activate its environment and restart `serve` (for the background service, run `runthere service install` again from that shell). |
| `'...' is there, but could not start` | The interpreter named in the file's first line, or the loader the program needs, is not on the worker. If the message names a Windows line ending, save the file with LF line endings. |
| `'...' is there but is not executable` | Run `chmod +x` on the file where you keep it and run again, or start it with its interpreter, as in `sh script.sh`. |
| A Python module is missing | Jobs use the worker's Python. Activate the environment before `runthere serve`. See [Dependencies](getting-started.md#dependencies-and-large-data). |
| `python3 -m venv` fails about `ensurepip` | On Debian and Ubuntu, run `sudo apt install python3-venv` on the worker. |
| Under `--docker`, your command is passed to another program | The image has an entrypoint, which applies as with `docker run`. Use another image. |
| An MCP client lists no `runthere` tools, or cannot start the server | The client may not have your shell's `PATH`: give the full path from `which runthere` as the command. Run `runthere mcp` in a terminal and type `{"jsonrpc":"2.0","id":1,"method":"ping"}`: it should answer `{"jsonrpc": "2.0", "id": 1, "result": {}}`. See [Use it from an MCP client](agents.md#use-it-from-an-mcp-client). |
| An MCP tool says the job is still running | It reached `max_wait` seconds; the job was not stopped. Call `runthere_wait` as the reply says, and do not submit the command again. |
| `refusing to upload a whole home or root directory` | `cd` into a project folder first. |
| `refusing to upload ...: your home directory is inside it` | `cd` into a project folder. If this folder is the project, as where a container or CI keeps the home directory inside it, add the line that the message names to its `.runthereignore`. |
| `the project is ... MB, over the worker's ... MB limit` | Leave data out with `.runthereignore`, or raise `serve --max-upload-mb`. |
| `Cannot read 'PATH'. Fix its permissions or add the path to .runthereignore.` | Fix the path's read permissions on the client, or add it to `.runthereignore`. |
| `cannot read .runthereignore: line ... is not valid UTF-8` | The file was saved in another encoding, as `Set-Content` does by default in Windows PowerShell 5.1. Open it in an editor, check the names and save it as UTF-8. |
| `cannot read .runthereignore: it mixes two encodings` | Windows PowerShell 5.1's `>>` adds UTF-16 to a UTF-8 file. Open the file in an editor, check the lines and save it as UTF-8. |
| `the worker does not have enough free disk space` | A new job needs its project's size and at least 1024 MB more (or `serve --min-free-mb`, if that is larger) to be free. Free disk space on the worker: `runthere worker clean` there, or `runthere rm <job-id>` from here. |
| `docker: ...` and `failed (exit 125)` | Docker could not start the container, for example because there is no image of that name, or `--docker-gpus` was given where Docker cannot use a GPU. The 125 is Docker's. Start `serve` again with options that work. |
| `the worker is on battery power` | Plug the worker in. Its owner can start it with `--allow-battery`. |
| `stopped: the worker's ...` or `killed (SIGKILL)` with a memory note | A [limit of the worker's owner](reference.md#limits-on-jobs) ended the job. |
| `serve` says it `does not apply it` or cannot hold a job to a limit | This system cannot enforce that limit without Docker. Leave the option out, or use `--docker`. |
| `the kernel does not offer the memory controller` | The kernel started with it turned off, as on some Raspberry Pi systems. It may need enabling on the boot command line, for example with `cgroup_enable=memory`, then a restart. In a container, the host may not have passed it down. Or leave out `--max-memory-mb`, or use `--docker`. |
| `the worker is busy` | You used `--no-queue`. Without it, the job waits its turn. |
| `the owner of this machine has paused it` | Nothing new is accepted until `runthere worker resume` is run on the worker, or a pause made with `--for` ends. If it is not your machine, ask its owner. |
| `you already have 20 unfinished jobs` | Wait for some, or cancel them with `runthere cancel <job-id>` (`--all` cancels all of them). |
| `job ... already has this command and these files` | You are watching the job you started before. Add `--new` to start another. |
| `job ... not found on this worker` | List jobs with `runthere jobs`. With several workers, add `--host NAME`. If the message says the job was sent to a worker that is no longer saved, use the name it has now, or pair with it again. Finished jobs are deleted after 7 days. |
| A path in your command turned into `C:/Program Files/Git/...` | Git Bash did that. Put `MSYS_NO_PATHCONV=1` in front of the command. |
| A worker inside WSL2 stops answering once its windows are closed | WSL shuts down when no Windows program is using it, also with the background service. Keep a WSL window open. See [Windows](getting-started.md#windows). |
| `the worker may not read ... as a script` | Save it as UTF-8 without a byte order mark. See [Windows](getting-started.md#windows). |
| `has Windows line endings` | Save the script with LF line endings. See [Windows](getting-started.md#windows). |
| A job shows `lost` | It was waiting when `serve` stopped, or the worker crashed, was killed or lost power before the job ended; the job's output says whether it had started. A file that the job was writing may be cut short, and `-o` downloads it: check it before you use it. Only an empty one does not replace a file here that has content. A job that had not started has no files to download. Run the job again if that is safe. |
| A job shows `cancelled` that nobody cancelled from here | Its output says why: the worker's owner cancelled it, `serve` was stopped while it ran, as at a reboot, or its token was revoked, or expired while it waited. |

If the worker says it could not save the finished job record, the job still reports its exit code
while that worker is running. After a restart, runthere restores the result from the owner's log
when the matching finish event is still available. Otherwise it may show as `lost` because the
final record never reached disk. Check the worker's free space and permissions before submitting
more jobs.

## Getting results

**`NOT written:`** Each path is followed by why: usually the job changed a file that also differs here, and your file was kept; it can also be that something stopped the write (permissions, or a file where a folder should be). The line after the list is a command that fetches the job's version into another folder, so you can compare the two. See [the rules](reference.md#getting-results).

| Problem | What to do |
|---|---|
| A file the job wrote is not here | Ask for it: `runthere pull <job-id> PATH`, or use `-o PATH` or `--changed` with `run`. `runthere jobs <job-id>` lists what changed. |
| `not written:` names a dotfile or `CLAUDE.md` | These are written only when named: `runthere pull <job-id> PATH`. |
| `--changed` downloads nothing and prints totals | The job changed more than 1000 files or 200 MB. Name what you need with `-o`. |
| `not written, this computer cannot hold them` | On Windows, the job made names that Windows cannot hold, or two that differ only in capitals. Have the job write other names, or pack them into an archive and download that. |
| `on this disk it is the same file as ...` | The job made two names that this disk keeps as one file, as a Mac's usually does with names that differ only in capitals. Have the job write names that differ in more than that, or pack them into an archive and download that. |
| `--changed` wrote nothing after a failed job | It writes only when the job succeeds. Name the files you want with `pull`. |

## Exit codes

A job's own exit code is passed through. These come from runthere:

| Code | Meaning |
|---|---|
| `2` | The command line could not be parsed. Check the options and the position of `--`. |
| `69` | `runthere wake --wait` sent the packet and the worker did not answer in time. See [The worker is asleep](#the-worker-is-asleep) |
| `75` | `--max-wait` ran out; run the `wait`, `run` or `pull` command that the message gives to carry on |
| `124` | The job hit its `--timeout` |
| `125` | runthere failed or refused the command (usage, network, token, upload), or a download was incomplete |
| `127` | The command could not be started on the worker |
| `130` | Cancelled or interrupted |
| `141` | The output pipe closed, for example when piping into `head`. |
| `128 + N` | A failed job was killed by signal N. For example, 137 can mean SIGKILL (9). Check whether the worker ran out of memory. |

After `job ... succeeded`, an exit code of 125 means only that a result was not written. Do not run the job again; read the message and use `pull`.

## Reporting a problem

[Open an issue](https://github.com/ApoorvSaxena0109/runthere/issues) with the command, the message, `runthere --version` and both operating systems. Issues are public: remove tokens (`rt_...`) and pairing codes. Report security problems [privately](../SECURITY.md).
