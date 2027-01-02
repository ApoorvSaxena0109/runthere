# Changelog

Notable changes to runthere are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/). While the version starts with 0, commands and options may still change between minor versions.

## [Unreleased]

### Changed

- A job that wrote many files is marked finished or cancelled much sooner on a Linux worker: its files are put on the disk with one flush of their filesystem instead of one for each file ([#16](https://github.com/ApoorvSaxena0109/runthere/issues/16)).

## [0.1.7] - 2027-01-02

### Added

- `runthere serve --approve`: a job starts only after the worker's owner agreed to it, with `runthere worker approve` on the worker. The command shows each waiting job with its whole command and asks; `runthere worker approve JOB_ID` and `--all` do not ask. The client and the MCP tools say that the job waits for its owner. `service install` takes the option too.
- The repository is a Claude Code plugin with the agent skill: `/plugin install runthere --marketplace ApoorvSaxena0109/runthere`. It also describes `runthere mcp` for the MCP Registry, in `server.json`.

### Security

- `runthere mcp` no longer runs Python files of the project on your own computer. Its tools start in the project folder, and a file there with the name of a Python module, such as `secrets.py` or `json.py`, was loaded in place of that module. An agent working in a folder you do not trust could be made to run its code this way, also with `--read-only`. `python -m runthere` is protected in the same way. The `runthere` command itself was not affected.
- More files that usually hold secrets stay on your computer: `.envrc`, `.gnupg`, `*.p8`, `*.kdbx`, `_netrc`, `.htpasswd`, `.my.cnf`, `.vault-token`, `.terraformrc`, `.terraform.d`, `.s3cfg`, `.boto`, `.databrickscfg`, `.dockercfg`, `kubeconfig`, and the logins in `.kube`, `.docker`, `.config/gcloud`, `.cargo` and `.gem`. All built-in secret names are now left out in any capitals on Linux too, as on macOS and Windows. If a job needs one of these files, pass what it needs with `--env` or `--env-file`.
- The warning about names that look like a secret comes before the files are sent, and in `--dry-run`. It also covers names such as `prod.env`.
- With `--docker`, a job may have at most 10000 processes and threads at once, so that one that starts them without end cannot bring the whole worker down. `serve --max-processes N` changes the number, and `0` turns the limit off.

### Changed

- `.jj`, `.tox`, `.nox`, `.ipynb_checkpoints`, `.direnv`, `.gradle` and `.terraform` are not uploaded.
- When a project is over the worker's limit, and after an upload of 100 MB or more, `run` names the files and folders that take the most room.
- Key files such as `*.jks`, `*.keystore` and `*.p8` that a job makes are downloaded only when asked for by name, like `*.pem` and `*.p12`.

### Fixed

- When a request fails inside the worker, the client says so. Before, the worker dropped the connection, and the client advised to check the firewall and the network. A damaged `pairing.json` counts as having no open code.
- `-o .env`, when a job makes a file of that name, no longer replaces your own `.env`, which was never uploaded. The same holds for every file that is kept home because it usually holds secrets: yours stays, and it is reported as a conflict. When `-o` replaces another file that the ignore rules had kept home, such as an older `dist/app`, runthere now says so ([#34](https://github.com/ApoorvSaxena0109/runthere/issues/34)).
- `runthere mcp` answers while a tool call is waiting for a job. Before, pings and other calls got no answer until the call ended, so a client could take the server for dead, and the agent could not read or cancel the job it was waiting for. A call that the client takes back now ends, its job keeps running, and the server no longer outlives its client by up to an hour.
- `runthere files` prints what the worker tells it as plain text of the expected kind, as the other commands do. A worker could send control characters to the client's terminal, and an odd reply ended in a traceback. Against a worker older than 0.1.6 it says which version runs there and how to upgrade it, instead of "not found".
- `runthere cancel` no longer says "Cancelled" about a job that succeeded, failed or ran out of time just before the request reached it. It says how the job ended, and with several jobs `--json` lists it under `finished`.
- On a Mac, a job could miss the lower priority that `--nice` gives it, when it was just then replacing itself with another program. The worker now checks that it worked, and tries again if not.

## [0.1.6] - 2027-01-01

**Upgrade both machines** to get all of this: several changes are on the worker. Upgrade with `pipx upgrade runthere`, `uv tool upgrade runthere` or `brew upgrade runthere`, then restart `runthere serve`.

In short: coding agents can use runthere as tools through MCP, a sleeping worker can be woken over the network, you can see and free what the worker keeps for you, pairing tries several addresses and says why none answered, and damaged files or a full disk no longer take a worker down.

### Changed

- The README now opens with what runthere does, a four-command example and its limits, before the demo.
- The README shows a second recording, a real run from a Linux desktop to a MacBook over Tailscale.
- The line `run` prints about Ctrl+C and a dropped connection no longer starts a sentence with a lowercase word.

### Fixed

- A damaged `tokens.json` no longer drops connections or fails running jobs: the worker answers that the token list is damaged, healthy jobs go on, and `runthere tokens` and `revoke` say so. `runthere revoke --all` discards the damaged list so that computers can pair again.
- A pairing code is no longer used up, and no token is left that nobody holds, when the worker cannot save the new token; the client is told to try again.
- A worker whose log cannot be written (a full disk) no longer drops the connection of a request that succeeded.
- `runthere pair` against an address that is not a runthere worker now says so, instead of reporting an internal error.
- `runthere worker reset` now revokes every token first and gives Docker 10 seconds to remove a leftover container, so a Docker that does not answer can no longer leave paired computers with access.
- A job whose process cannot be stopped after a cancel or timeout (for example stuck on a hung mount) no longer holds its place for ever: after 10 seconds it is recorded as lost, with a note saying so.
- With `--max-job-disk-mb`, measuring a job's folder no longer delays a cancel, a timeout or a revoked token on a job that made very many files.
- Commands no longer crash with a traceback when the home directory cannot be found, as in a container run with an arbitrary user ID. `run` and `check` work with `RUNTHERE_HOME` set; without it the message says to set `RUNTHERE_HOME` or `HOME`.
- `pair` and `login` no longer crash when standard input is closed, and runthere's messages stay on stderr, so `--json` still prints one object, when standard error is closed.
- One damaged entry in `hosts.json` no longer disables every command. The message names the entry and says to remove it with `runthere forget NAME`; the other saved workers keep working and nothing is deleted. A damaged `listen.json` no longer crashes `new-token`.
- `runthere code` now grants what `runthere serve` was started with (`--token-days`, `--max-days`, `--code-ttl`, `--no-renew`); before, a later code silently gave the default 30 days. An option given to `code` itself still wins. The background service starts `serve --no-code`, so its codes still use the defaults unless `code` is given the options.
- `runthere pair` checks the address, the port and the `--name` before it asks for the code, so a typo costs no typing and no try. `--ip ,` no longer crashes, an address that cannot be one (such as `999.1.1.1`) is not blamed on Tailscale, and a name that cannot be used in a command (empty, starting with a dash) is refused.
- A pairing code that no longer works now says why: expired (and how long ago), already used, or cancelled after too many wrong tries.
- `run` says which files it sent although their names look like secrets (`credentials.json`, `api_key.txt`, ...) and how to keep them off the worker, and it lists every skipped file up to 20 instead of "and 1 more". `.git-credentials`, `.pgpass`, `*.jks` and `*.keystore` are left out by default too.
- The worker's certificate and key are written whole, the certificate last, and a damaged or mismatched pair is named instead of failing with a traceback on every start. A job whose log cannot be opened no longer leaks a file descriptor, and the event log keeps three older files instead of one.
- The line printed by `run` no longer suggests `wait` after Ctrl+C; it says the job keeps running if the connection drops and that Ctrl+C cancels it.
- With `--max-job-disk-mb`, a job in a retained workspace (`run --workspace`) is measured by what it adds, not by what earlier jobs left there; before, a workspace that had grown past the limit made every later job fail.
- `runthere jobs` lists the newest 20 jobs and every unfinished one, as `--json` already did, and says how many older ones are left out; `-n N` still picks the count.
- Pairing a worker again says that the earlier token still works and how to revoke it.
- `runthere service` waits 45 seconds, not 30, for a stop, restart or removal, because the unit may take its whole 30-second grace period to end a job.
- In a pipe or under an agent, `run` and `pull` print a plain progress line every 15 seconds once a transfer has lasted 10 seconds, so that a large upload is not mistaken for a hang; a terminal still gets its live line.

### Added

- `runthere files` shows what the worker keeps for you: the uploaded files held for reuse, each job's folder size (largest first) and the worker's free disk. `runthere files free --cache` deletes the uploaded files (refused while a job is unfinished) and `runthere files free --jobs` removes finished jobs, as `rm --finished` does.
- `runthere wake [NAME] [--mac ADDRESS] [--broadcast ADDRESS] [--wait SECONDS]` wakes a sleeping worker with a Wake-on-LAN packet and, with `--wait`, waits until it answers (exit 69 if it does not). It works only from a computer on the worker's own network and for a worker set to wake for it; the packet does not cross Tailscale or the internet, and `wake` says so. A worker now tells the MAC addresses of its network cards to a computer that pairs; `runthere worker status` shows them.
- `run --wake` and `check --wake` wake a worker that does not answer and wait for it (`--wake-wait SECONDS`, default 60). Without them, the message for an unreachable worker that has a saved MAC address adds `It may be asleep: runthere wake NAME --wait 60`. The new troubleshooting section [The worker is asleep](https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md#the-worker-is-asleep) has the steps for macOS, Windows and Linux.
- `runthere mcp` is a Model Context Protocol server, so coding agents such as Claude Code, Cursor and Codex can use runthere as tools: workers, check, run, jobs, wait, logs, pull and cancel. `--read-only` offers only the tools that look, and `--worker NAME` fixes the worker.
- `runthere pair --ip A,B` takes several addresses and uses the first that answers. Where Tailscale runs on the client its addresses are tried first, and where it does not they are skipped. When `serve` or `code` finds a Tailscale address next to a network one, they print a single `pair` command for both.
- When no address answers, `pair` says why for each one: another network, nothing listening, a worker that accepts the connection but does not answer (it may be paused), or a Tailscale address on a computer without Tailscale.

## [0.1.5] - 2026-12-30

**Upgrade both machines** to get all of this: several changes are on the worker. Upgrade with `pipx upgrade runthere`, `uv tool upgrade runthere` or `brew upgrade runthere`, then restart `runthere serve`.

In short: stop or revoke several things at once, pick a worker per shell, read job variables from a file, give Docker jobs more shared memory, and paired computers can no longer be locked out by silent connections.

### Added

- Set `RUNTHERE_HOST` to choose a saved worker for one shell without changing the default. An explicit `--host` still wins ([#89](https://github.com/ApoorvSaxena0109/runthere/issues/89)). Thanks to [sws168](https://github.com/sws168) ([#327](https://github.com/ApoorvSaxena0109/runthere/pull/327)).
- The getting-started guide now says what a job sees inside the Docker container: the `/work` and `/cache` mounts, the worker uid/gid, dropped capabilities, `HOME=/tmp`, and which variables are set ([#63](https://github.com/ApoorvSaxena0109/runthere/issues/63)). Thanks to [ShehrozSamar](https://github.com/ShehrozSamar) ([#308](https://github.com/ApoorvSaxena0109/runthere/pull/308)).
- `run --env-file FILE` reads job variables from a local `KEY=VALUE` file; values given with `--env` take precedence ([#64](https://github.com/ApoorvSaxena0109/runthere/issues/64)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#315](https://github.com/ApoorvSaxena0109/runthere/pull/315)).
- `runthere revoke` takes several token IDs, and `runthere revoke --expired` removes the tokens that have ended ([#101](https://github.com/ApoorvSaxena0109/runthere/issues/101)). Thanks to [AtharvKhanna](https://github.com/AtharvKhanna) ([#324](https://github.com/ApoorvSaxena0109/runthere/pull/324)).
- `runthere cancel` accepts several job IDs, and `runthere cancel --all` cancels all your unfinished jobs on the chosen worker ([#129](https://github.com/ApoorvSaxena0109/runthere/issues/129)). Thanks to [AtharvKhanna](https://github.com/AtharvKhanna) ([#325](https://github.com/ApoorvSaxena0109/runthere/pull/325)).
- The worker owner can set `--docker-shm-size` with `serve` or `service install` to set the size of each Docker job's `/dev/shm` ([#85](https://github.com/ApoorvSaxena0109/runthere/issues/85)). Thanks to [SimplyMar](https://github.com/SimplyMar) ([#329](https://github.com/ApoorvSaxena0109/runthere/pull/329)).

### Fixed

- Connections that never show a token no longer keep paired clients out by taking all 64 places on a worker: when the places run out, one of those connections is closed to make room ([#15](https://github.com/ApoorvSaxena0109/runthere/issues/15)). Thanks to [nightlab-agent](https://github.com/nightlab-agent) ([#328](https://github.com/ApoorvSaxena0109/runthere/pull/328)).

## [0.1.4] - 2026-12-28

**Upgrade both machines** to get all of this: several changes are on the worker. Upgrade with `pipx upgrade runthere`, `uv tool upgrade runthere` or `brew upgrade runthere`, then restart `runthere serve`.

### Added

- A terminal shows one line of progress while files are uploaded and downloaded ([#53](https://github.com/ApoorvSaxena0109/runthere/issues/53)).
- A job's output says when processes it left running were stopped ([#81](https://github.com/ApoorvSaxena0109/runthere/issues/81)).
- A mistyped pairing code is caught before it reaches the worker, and a wrong one says how many tries are left ([#76](https://github.com/ApoorvSaxena0109/runthere/issues/76)).
- `pull` accepts `-o`, like `run` and `wait`, and `pair` says which address it is connecting to.
- `runthere run --dry-run` lists what would be uploaded, largest first, with what is left out, and sends nothing. It needs no pairing ([#54](https://github.com/ApoorvSaxena0109/runthere/issues/54)).
- `runthere tokens` and `runthere worker status` mark the tokens that one computer got by pairing more than once, and `runthere revoke ID --same-client` revokes them together. `revoke ID` names the others that are still active.
- `runthere worker cancel --token ID` cancels the running and queued jobs of one token and leaves the token active ([#130](https://github.com/ApoorvSaxena0109/runthere/issues/130)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#317](https://github.com/ApoorvSaxena0109/runthere/pull/317)).
- The worker event log records when `runthere code` opens a pairing code (never the code itself) and successful client job removals with the job and token IDs ([#131](https://github.com/ApoorvSaxena0109/runthere/issues/131)). Thanks to [ramlokesh05](https://github.com/ramlokesh05) ([#314](https://github.com/ApoorvSaxena0109/runthere/pull/314)).
- On Windows, `runthere run` warns when a script in the command uses UTF-16 or starts with a UTF-8 byte order mark ([#107](https://github.com/ApoorvSaxena0109/runthere/issues/107)). Thanks to [lord7a7](https://github.com/lord7a7) ([#300](https://github.com/ApoorvSaxena0109/runthere/pull/300)).
- `runthere rm --finished` removes every finished job on the chosen worker, leaving queued and running jobs alone ([#47](https://github.com/ApoorvSaxena0109/runthere/issues/47)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#304](https://github.com/ApoorvSaxena0109/runthere/pull/304)).
- `runthere worker pause --for 2h` resumes the worker automatically when the time is up ([#167](https://github.com/ApoorvSaxena0109/runthere/issues/167)). Thanks to [sws168](https://github.com/sws168) ([#307](https://github.com/ApoorvSaxena0109/runthere/pull/307)).
- `runthere jobs` can filter by state and current folder, and show the newest N matches across workers ([#79](https://github.com/ApoorvSaxena0109/runthere/issues/79)). Thanks to [leofratu](https://github.com/leofratu) ([#303](https://github.com/ApoorvSaxena0109/runthere/pull/303)).
- `runthere service status` shows the installed job slots, limits and Docker settings in text and JSON ([#114](https://github.com/ApoorvSaxena0109/runthere/issues/114)).
- `runthere check` says when an installed copy of the agent skill is out of date, and how to update it ([#95](https://github.com/ApoorvSaxena0109/runthere/issues/95)). Thanks to [sws168](https://github.com/sws168) ([#287](https://github.com/ApoorvSaxena0109/runthere/pull/287)).
- Examples of an incremental `make` build in a retained workspace ([#69](https://github.com/ApoorvSaxena0109/runthere/issues/69)). Thanks to [leofratu](https://github.com/leofratu) ([#292](https://github.com/ApoorvSaxena0109/runthere/pull/292)).
- An example of reusing an offline Python environment on the worker ([#94](https://github.com/ApoorvSaxena0109/runthere/issues/94)). Thanks to [sws168](https://github.com/sws168) ([#289](https://github.com/ApoorvSaxena0109/runthere/pull/289)).
- A short checklist for lending a machine to someone else and taking access back. Thanks to [zaiduuxd](https://github.com/zaiduuxd) ([#277](https://github.com/ApoorvSaxena0109/runthere/pull/277)).

### Changed

- DSA and ECDSA private keys and `.p12`, `.pfx` and `.ppk` files are now left out of uploads and changed-file downloads, like other secret files. `.runthereignore` cannot bring them back; a job that needs one must get it another way ([#24](https://github.com/ApoorvSaxena0109/runthere/issues/24)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#306](https://github.com/ApoorvSaxena0109/runthere/pull/306)).

### Fixed

- After `runthere worker reset`, the certificate error names the saved worker and gives the `runthere pair --name NAME` command that replaces it. When `pair` saves a new entry next to one with the same address and another certificate, it says how to remove the old one, and the first job it suggests goes to the new one ([#29](https://github.com/ApoorvSaxena0109/runthere/issues/29)).
- `run` and `wait` say when a queued job is not starting because the worker's owner paused it or it is on battery ([#82](https://github.com/ApoorvSaxena0109/runthere/issues/82)).
- On Windows and macOS, a `.runthereignore` pattern line that is not valid UTF-8 now stops the upload with a message naming the line, where it used to match nothing. On Linux it is still matched byte for byte, and a note says so.
- In `.runthereignore`, `a/**/b` now also leaves out `a/b`, with or without a leading `/` or `./`.
- `runthere run` refuses a folder that contains your home directory, and `runthere check` does not look at one. If your home directory is inside the project, leave it out with a line in `.runthereignore`; the message names the line.
- `runthere tunnel` says that ssh is missing before it prints any instructions, forwards the port `serve` last listened on unless you give `--port`, and warns if nothing answers on that port ([#150](https://github.com/ApoorvSaxena0109/runthere/issues/150)).
- `runthere find` says when a saved address answers with a different certificate, and what to check before pairing again ([#112](https://github.com/ApoorvSaxena0109/runthere/issues/112)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#312](https://github.com/ApoorvSaxena0109/runthere/pull/312)).
- Uploads no longer report the skill link made by `agent install --project` as skipped when the original skill file is included ([#74](https://github.com/ApoorvSaxena0109/runthere/issues/74)). Thanks to [Pyara-Singh](https://github.com/Pyara-Singh) ([#301](https://github.com/ApoorvSaxena0109/runthere/pull/301)).
- `run --workspace` removes empty uploaded folders that are gone from the project, while keeping folders made or populated by jobs ([#153](https://github.com/ApoorvSaxena0109/runthere/issues/153)). Thanks to [SimplyMar](https://github.com/SimplyMar) ([#293](https://github.com/ApoorvSaxena0109/runthere/pull/293)).
- On Windows, suggested commands preserve apostrophes in Git Bash and quote worker names with spaces for Command Prompt ([#151](https://github.com/ApoorvSaxena0109/runthere/issues/151)). Thanks to [lord7a7](https://github.com/lord7a7) ([#295](https://github.com/ApoorvSaxena0109/runthere/pull/295)).
- `serve --max-memory-mb` says when the kernel does not offer the memory controller, and how it may be enabled ([#136](https://github.com/ApoorvSaxena0109/runthere/issues/136)). Thanks to [AtharvKhanna](https://github.com/AtharvKhanna) ([#296](https://github.com/ApoorvSaxena0109/runthere/pull/296)).
- `wait`, `logs`, `pull`, `cancel`, `rm` and `jobs ID` say when a job was sent to a worker that is no longer saved, and which ([#59](https://github.com/ApoorvSaxena0109/runthere/issues/59)). Thanks to [AtharvKhanna](https://github.com/AtharvKhanna) ([#297](https://github.com/ApoorvSaxena0109/runthere/pull/297)).
- A job's message about its state starts on its own line, even when its output did not end one ([#55](https://github.com/ApoorvSaxena0109/runthere/issues/55)). Thanks to [sws168](https://github.com/sws168) ([#291](https://github.com/ApoorvSaxena0109/runthere/pull/291)).
- `jobs --json` keeps unfinished jobs listed even after 20 newer jobs finish ([#70](https://github.com/ApoorvSaxena0109/runthere/issues/70)). Thanks to [leofratu](https://github.com/leofratu) ([#283](https://github.com/ApoorvSaxena0109/runthere/pull/283)).
- `serve`, `service install` and `setup` say that a worker bound to `localhost` can only be reached from the same machine ([#111](https://github.com/ApoorvSaxena0109/runthere/issues/111)). Thanks to [sws168](https://github.com/sws168) ([#282](https://github.com/ApoorvSaxena0109/runthere/pull/282)).
- `check --json` keeps the error type when all saved workers fail for the same reason ([#58](https://github.com/ApoorvSaxena0109/runthere/issues/58)). Thanks to [sws168](https://github.com/sws168) ([#281](https://github.com/ApoorvSaxena0109/runthere/pull/281)).
- `use` and `hosts` remind you when `RUNTHERE_TOKEN` overrides the saved worker ([#60](https://github.com/ApoorvSaxena0109/runthere/issues/60)). Thanks to [sws168](https://github.com/sws168) ([#280](https://github.com/ApoorvSaxena0109/runthere/pull/280)).
- A full temporary folder or disk quota during upload says so and what to do ([#98](https://github.com/ApoorvSaxena0109/runthere/issues/98)). Thanks to [sws168](https://github.com/sws168) ([#290](https://github.com/ApoorvSaxena0109/runthere/pull/290)).
- A file name that is not UTF-8 is shown readably, with how to get past it ([#99](https://github.com/ApoorvSaxena0109/runthere/issues/99)). Thanks to [sws168](https://github.com/sws168) ([#288](https://github.com/ApoorvSaxena0109/runthere/pull/288)).
- On Windows, a drive path or wildcard given to `-o` or `pull` gets a message that says what to give instead ([#108](https://github.com/ApoorvSaxena0109/runthere/issues/108)). Thanks to [sws168](https://github.com/sws168) ([#286](https://github.com/ApoorvSaxena0109/runthere/pull/286)).
- `run` warns that `!` lines in `.runthereignore` do nothing ([#100](https://github.com/ApoorvSaxena0109/runthere/issues/100)). Thanks to [sws168](https://github.com/sws168) ([#285](https://github.com/ApoorvSaxena0109/runthere/pull/285)).
- On Windows, `check` finds Python that is only reachable through the `py` launcher ([#109](https://github.com/ApoorvSaxena0109/runthere/issues/109)). Thanks to [sws168](https://github.com/sws168) ([#284](https://github.com/ApoorvSaxena0109/runthere/pull/284)).

## [0.1.3] - 2026-12-27

**Upgrade both machines.** Several fixes, among them the one that keeps `run --workspace` from deleting a file you add to `.runthereignore`, need the new version on the computer you work on and on the worker. Upgrade with `pipx upgrade runthere`, `uv tool upgrade runthere` or `brew upgrade runthere`, then restart `runthere serve`.

### Added

- The README is now also in Korean and Brazilian Portuguese. Thanks to [Song-d-s](https://github.com/Song-d-s) ([#253](https://github.com/ApoorvSaxena0109/runthere/pull/253)) and [0lucasf](https://github.com/0lucasf) ([#260](https://github.com/ApoorvSaxena0109/runthere/pull/260)).
- A support page, `SUPPORT.md`, says where to ask and what to include. Thanks to [zaiduuxd](https://github.com/zaiduuxd) ([#274](https://github.com/ApoorvSaxena0109/runthere/pull/274)).
- Uploads now leave out `.hg`, `.svn` and environments containing a `conda-meta/` directory. Thanks to [karabarez](https://github.com/karabarez) ([#269](https://github.com/ApoorvSaxena0109/runthere/pull/269)).
- `run --json` includes capped lists and total counts of ignored and skipped upload paths in `data.project`. Thanks to [karabarez](https://github.com/karabarez) ([#268](https://github.com/ApoorvSaxena0109/runthere/pull/268)).
- `worker status` shows the running worker's version and suggests a restart when it differs from the installed command. Thanks to [leofratu](https://github.com/leofratu) ([#262](https://github.com/ApoorvSaxena0109/runthere/pull/262)).
- `check` shows how long each worker keeps finished jobs. `run` and `wait` also mention it when you leave changes on the worker. Thanks to [leofratu](https://github.com/leofratu) ([#252](https://github.com/ApoorvSaxena0109/runthere/pull/252)).
- `runthere help` and `runthere help COMMAND` work like `--help`. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#241](https://github.com/ApoorvSaxena0109/runthere/pull/241)).
- `serve` prints timestamped job starts and final states with exit codes and elapsed time. Thanks to [karabarez](https://github.com/karabarez) ([#270](https://github.com/ApoorvSaxena0109/runthere/pull/270)).
- `check` reports the versions of `git`, `uv` and `ffmpeg`. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#242](https://github.com/ApoorvSaxena0109/runthere/pull/242)).
- `worker status` shows the disk space that each token uses. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#247](https://github.com/ApoorvSaxena0109/runthere/pull/247)).
- The website's front page shows the Homebrew install command. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#229](https://github.com/ApoorvSaxena0109/runthere/pull/229)).
- The version warning of `check`, and the summary of `setup`, say which side is older and point to the update steps.
- The update steps in the guide say how to restart or refresh the worker, background service included.
- Examples for several workers, a `uv` project and VS Code tasks, and a guide to running a Jupyter notebook. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#232](https://github.com/ApoorvSaxena0109/runthere/pull/232)).
- The website links to the README in Traditional Chinese, Simplified Chinese, Japanese and Spanish ([#174](https://github.com/ApoorvSaxena0109/runthere/issues/174)). Thanks to [sahillshah](https://github.com/sahillshah) ([#249](https://github.com/ApoorvSaxena0109/runthere/pull/249)).
- `check` shows the runthere version here and on the worker, and warns when they differ. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#225](https://github.com/ApoorvSaxena0109/runthere/pull/225)).
- `run --json` says in `data.attached` whether it joined a job that was already unfinished. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#226](https://github.com/ApoorvSaxena0109/runthere/pull/226)).
- `jobs --json` includes the local project folder for each job, or `null` if this computer has no record of it. Thanks to [leofratu](https://github.com/leofratu) ([#218](https://github.com/ApoorvSaxena0109/runthere/pull/218)).
- `run`, `wait` and `pull` show examples in `--help`, and `runthere --help` links to the guide and troubleshooting ([#144](https://github.com/ApoorvSaxena0109/runthere/issues/144)). Thanks to [sogav21](https://github.com/sogav21) ([#221](https://github.com/ApoorvSaxena0109/runthere/pull/221)).
- An example of a long data analysis whose input stays on the worker ([#217](https://github.com/ApoorvSaxena0109/runthere/issues/217)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#222](https://github.com/ApoorvSaxena0109/runthere/pull/222)).
- `runthere code` prints the address of the running worker and the `pair` command to use on the other machine.
- `pull --max-wait SECONDS` returns within that time with exit 75 and the files written so far; running the same `pull` again gets the rest.

### Fixed

- A job whose final record could not be saved recovers its finished state after a restart from the matching owner-log event ([#257](https://github.com/ApoorvSaxena0109/runthere/issues/257)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#258](https://github.com/ApoorvSaxena0109/runthere/pull/258)).
- Queued jobs take turns across tokens, so one token cannot hold up the others ([#168](https://github.com/ApoorvSaxena0109/runthere/issues/168)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#250](https://github.com/ApoorvSaxena0109/runthere/pull/250)).
- A successful download removes leftover `.runthere-part` files of the same file ([#155](https://github.com/ApoorvSaxena0109/runthere/issues/155)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#254](https://github.com/ApoorvSaxena0109/runthere/pull/254)).
- `worker clean` names a finished job whose record cannot be read as damaged, and removes it, also while `serve` runs ([#157](https://github.com/ApoorvSaxena0109/runthere/issues/157)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#256](https://github.com/ApoorvSaxena0109/runthere/pull/256)).
- The Windows guide now says that all client commands run natively, including `cancel` and `rm`. Thanks to [sogav21](https://github.com/sogav21) ([#275](https://github.com/ApoorvSaxena0109/runthere/pull/275)).
- `jobs` no longer lists the same job more than once when its worker is saved under several names ([#103](https://github.com/ApoorvSaxena0109/runthere/issues/103)). Thanks to [SimplyMar](https://github.com/SimplyMar) ([#272](https://github.com/ApoorvSaxena0109/runthere/pull/272)).
- Failed jobs killed by a signal show its name and the client exit status in `run` and `wait`. Thanks to [karabarez](https://github.com/karabarez) ([#267](https://github.com/ApoorvSaxena0109/runthere/pull/267)).
- `address` rejects malformed ports before replacing saved addresses. `pair --ip` explains how to remove a username and `RUNTHERE_ADDRESS` accepts a pasted URL with a port. Thanks to [CyberKun](https://github.com/CyberKun) ([#263](https://github.com/ApoorvSaxena0109/runthere/pull/263)).
- Empty `--host` and `--into` values now stop the command with a usage error so an unset shell variable cannot select the default worker or download folder. Thanks to [sws168](https://github.com/sws168) ([#259](https://github.com/ApoorvSaxena0109/runthere/pull/259)).
- `--changed` no longer counts a virtual environment the job made, whatever its folder is named, so the real results still come back. A folder asked for by name is still fetched whole. This needs the new version on the worker. Thanks to [gravion-ux](https://github.com/gravion-ux) ([#271](https://github.com/ApoorvSaxena0109/runthere/pull/271)).
- Running `service install` again, or `setup` on a worker that already has the service, keeps the installed slots, Docker options, stay-awake, boot, tunnel and limits unless you say otherwise. `--reset` goes back to the defaults, and `--no-boot`, `--no-tunnel`, `--no-stay-awake` and `--no-docker` turn one setting off. The summary shows the slots and what changes.
- Troubleshooting gives the firewalld commands for opening the worker's port.
- The uninstall steps say to revoke a client's tokens on each worker.
- `run --workspace` no longer deletes the worker's copy of a file that you add to `.runthereignore`. This needs the new version on both machines.
- `wait --into DIR` now asks you to select files with `-o` or `--changed` instead of silently ignoring the destination. Thanks to [leofratu](https://github.com/leofratu) ([#255](https://github.com/ApoorvSaxena0109/runthere/pull/255)).
- `service install --docker` carries `DOCKER_HOST` into the background service. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#243](https://github.com/ApoorvSaxena0109/runthere/pull/243)).
- The worker no longer offers the addresses of Podman, LXD, LXC and Incus bridges. Thanks to [MFTTT11](https://github.com/MFTTT11) ([#240](https://github.com/ApoorvSaxena0109/runthere/pull/240)).
- The uninstall guide includes Homebrew and Windows commands and the default Windows data folder. Thanks to [sogav21](https://github.com/sogav21) ([#276](https://github.com/ApoorvSaxena0109/runthere/pull/276)).
- `setup` runs its steps with the environment of a login shell on the other machine. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#197](https://github.com/ApoorvSaxena0109/runthere/pull/197)).
- A download that meets a read-only file on Windows says how to clear it. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#204](https://github.com/ApoorvSaxena0109/runthere/pull/204)).
- A progress bar no longer pushes earlier lines out of the output shown by `--tail` ([#87](https://github.com/ApoorvSaxena0109/runthere/issues/87)). Thanks to [SimplyMar](https://github.com/SimplyMar) ([#228](https://github.com/ApoorvSaxena0109/runthere/pull/228)).
- On Windows, runthere now writes its redirected messages in UTF-8 so file names and suggested commands keep characters outside the local code page ([#83](https://github.com/ApoorvSaxena0109/runthere/issues/83)). Thanks to [ARTA-MA](https://github.com/ARTA-MA) ([#246](https://github.com/ApoorvSaxena0109/runthere/pull/246)).
- `run` and `logs -f` no longer drop the rest of the output when a job ended while the connection was lost and much of it was still unread.
- The `wait` commands in `next` and in the messages that say how to resume keep your `--tail N`.
- `pull --json` on a queued or running job now gives a `wait` command in `next`.
- `agent show --short` forbids the same commands as the full skill, names `-o` and `--host`, and says that exit code 75 can be a failed job's own.
- The agent skill says when to pass `run --timeout` and how to stop a stuck job.
- The agent skill says how to search the whole output of a finished job.

## [0.1.2] - 2026-12-26

### Added

- `runthere tokens --json` lists issued tokens under `data.tokens` for scripts. Thanks to [Ayushsingh0002](https://github.com/Ayushsingh0002) ([#191](https://github.com/ApoorvSaxena0109/runthere/pull/191)).
- `jobs` shows exit codes and run times in the table for one or several workers. Thanks to [karabarez](https://github.com/karabarez) ([#38](https://github.com/ApoorvSaxena0109/runthere/pull/38)).
- The documentation site has Copy buttons for PowerShell commands and the coding agent prompt ([#140](https://github.com/ApoorvSaxena0109/runthere/issues/140)). Thanks to [sahillshah](https://github.com/sahillshah) ([#212](https://github.com/ApoorvSaxena0109/runthere/pull/212)).

### Changed

- `agent show --short` prints a short version of the skill for instruction files such as `AGENTS.md`, and works with `--json`. Thanks to [Lebyy](https://github.com/Lebyy) ([#195](https://github.com/ApoorvSaxena0109/runthere/pull/195)).
- `agent install` now suggests starting a new agent session and trying the installed skill ([#145](https://github.com/ApoorvSaxena0109/runthere/issues/145)). Thanks to [Rohiitgoswamii](https://github.com/Rohiitgoswamii) ([#213](https://github.com/ApoorvSaxena0109/runthere/pull/213)).
- `forget` now reports a change of default worker. Thanks to [karabarez](https://github.com/karabarez) ([#39](https://github.com/ApoorvSaxena0109/runthere/pull/39)).
- `runthere rm` accepts several finished job IDs and attempts each removal. Thanks to [karabarez](https://github.com/karabarez) ([#43](https://github.com/ApoorvSaxena0109/runthere/pull/43)).
- The agent skill now explains how much output a running job returns ([#49](https://github.com/ApoorvSaxena0109/runthere/issues/49)). Thanks to [leofratu](https://github.com/leofratu) ([#139](https://github.com/ApoorvSaxena0109/runthere/pull/139)).
- The Windows CI job also runs the client tests that need no worker on the same machine. Thanks to [manojLuffy](https://github.com/manojLuffy), the first outside contributor ([#17](https://github.com/ApoorvSaxena0109/runthere/pull/17)).

### Fixed

- `pull` without a job ID no longer says that a path is required too, on Python older than 3.12. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#196](https://github.com/ApoorvSaxena0109/runthere/pull/196)).
- A discharging UPS now counts as battery power, both when the worker decides whether to take a job and when it decides whether to stay awake. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#198](https://github.com/ApoorvSaxena0109/runthere/pull/198)).
- Job records and hash caches on the client are removed after 90 days without use. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#205](https://github.com/ApoorvSaxena0109/runthere/pull/205)).
- A job keeps its actual exit code when the worker cannot save its final record, and the worker reports the write failure ([#156](https://github.com/ApoorvSaxena0109/runthere/issues/156)). Thanks to [jayantkjais](https://github.com/jayantkjais) ([#200](https://github.com/ApoorvSaxena0109/runthere/pull/200)).
- Asking for an output folder with no files now reports its name instead of silently writing nothing ([#154](https://github.com/ApoorvSaxena0109/runthere/issues/154)). Thanks to [SimplyMar](https://github.com/SimplyMar) ([#203](https://github.com/ApoorvSaxena0109/runthere/pull/203)).
- A Docker daemon that hangs no longer blocks the worker while it cleans up after a job. Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#148](https://github.com/ApoorvSaxena0109/runthere/pull/148)).
- On Linux, a job that started at the same moment as another could keep the full priority.
- Pairing-code lifetime output now includes any remaining seconds instead of rounding down to whole minutes ([#178](https://github.com/ApoorvSaxena0109/runthere/issues/178)). Thanks to [Nrknhackall](https://github.com/Nrknhackall) ([#189](https://github.com/ApoorvSaxena0109/runthere/pull/189)).
- The short form of `runthere run` now refuses a misplaced `run` after its options instead of sending it as the program to run on the worker ([#56](https://github.com/ApoorvSaxena0109/runthere/issues/56)). Thanks to [Ansh-vishwakarma26](https://github.com/Ansh-vishwakarma26) ([#209](https://github.com/ApoorvSaxena0109/runthere/pull/209)).
- A job stopped by `--max-job-disk-mb` or `--min-free-mb` that exited 0 on the way out was reported as a success, and `--changed` downloaded its unfinished files ([#28](https://github.com/ApoorvSaxena0109/runthere/issues/28)).
- A relative `RUNTHERE_HOME` now gives jobs an absolute cache path. Thanks to [karabarez](https://github.com/karabarez) ([#40](https://github.com/ApoorvSaxena0109/runthere/pull/40)).
- Unreadable project files now produce a usage error with permission and ignore advice. Thanks to [karabarez](https://github.com/karabarez) ([#42](https://github.com/ApoorvSaxena0109/runthere/pull/42)).
- A mistyped command that is close to a real one, such as `runthere log`, now names the command that was probably meant (`runthere logs`). Thanks to [gravion-ux](https://github.com/gravion-ux) ([#21](https://github.com/ApoorvSaxena0109/runthere/pull/21)).
- `new-token --ip host:port` now splits the address, as `pair --ip` already did, instead of issuing a token for `host:port:port` that could never be used. Thanks to [gravion-ux](https://github.com/gravion-ux) ([#51](https://github.com/ApoorvSaxena0109/runthere/pull/51)).
- `agent install` now names a broken skills folder link and tells the user how to fix it. Thanks to [axmeliee](https://github.com/axmeliee) ([#22](https://github.com/ApoorvSaxena0109/runthere/pull/22)).
- Documentation headings now show their `#` links on devices without hover ([#184](https://github.com/ApoorvSaxena0109/runthere/issues/184)). Thanks to [sahillshah](https://github.com/sahillshah) ([#190](https://github.com/ApoorvSaxena0109/runthere/pull/190)).

## [0.1.1] - 2026-12-25

**Upgrade both machines.** With 0.1.0, downloading results after the other machine lost power could replace a good file with an empty one, and a line added to `.runthereignore` with PowerShell's `>>` was ignored, so the file it named was uploaded. Upgrade with `pipx upgrade runthere`, `uv tool upgrade runthere` or `brew upgrade runthere`, then restart `runthere serve`.

### Changed

- When more than one worker is saved, the line that shows the job ID also names the worker.
- The `--json` replies of `run` and `wait` name the worker in `job.worker`.
- With several workers, `check --json` includes each worker's limits in `data.workers`.
- The agent skill says how to get runthere where it is missing, and `skills/runthere/SKILL.md` is a copy of it for skill directories.
- A `.runthereignore` line that ends in `/`, such as `data/`, now leaves out folders only. A file of that name, which was left out before, is now uploaded.
- In a `run --workspace` folder, a file that a job made and that you have since only downloaded is no longer put back to your older copy when a later job changes it.
- `setup` installs the latest release from PyPI on the other machine, not the newest code on GitHub.
- Links and special files that a job makes are still not downloaded, but are now named after a download and by `jobs JOB_ID`.
- The release notes install by name, from PyPI or Homebrew, and `install.sh` advises `pipx install runthere` where uv is missing.

### Fixed

- `pair`, `setup` and `login` with `--name` now say when the saved worker of that name had another certificate. If it was another machine, its token stays valid until it is revoked there.
- When a saved worker cannot be reached at `RUNTHERE_ADDRESS`, or shows another certificate there, the error now mentions the variable.
- `run --env NAME=VALUE` also notes that the value is visible to other users when it is a URL with a password, or the name has `PAT` as a word.
- The reference and the agent skill say that `next` is null once `run --detach` has submitted the job, and the skill says where to look for a worker's tools.
- `run --workspace` no longer reports an up-to-date build after an output that its job made was downloaded with `-o` and uploaded again. In a workspace kept by 0.1.0, delete downloaded outputs once after upgrading the worker.
- A `.runthereignore` saved as UTF-16 is read, and it accepts a leading `./` and, on Windows, backslashes. On macOS the built-in secret names are left out in any capitals.
- A refused `RUNTHERE_TOKEN` is named as the source, and `pair`, `login` and `setup` say that it still overrides saved workers.
- Ctrl+C while the worker is taking a job now cancels it, or says that it may have been created. `--max-wait` running out at that moment no longer reports `not_submitted`.
- Losing the worker while waiting says how to resume. Suggested commands keep `--max-wait`, and no longer add `--host` where that would turn `RUNTHERE_ADDRESS` off.
- `--tail N` prints the last N lines even when they exceed 64 KB, reading back up to 4 MB, and with a large `--tail` the `output_tail` of `--json` no longer starts with half a line.
- A script whose interpreter is missing, or whose first line ends in CR LF, is no longer reported as not found. A lost job says why, and a `run` that is streaming a running job's output when the worker stops is told that the job was cancelled.
- Downloads: two names that are one file on this disk are reported as such, files not written are no longer all said to differ, and items the worker could not list are mentioned.
- Clearer messages: the certificate error names `worker reset`, `code` says when `serve` is not running, the list of links not uploaded says how many more there are, the `worker reset` summary reads correctly, and the help of `pull --changed` says that the job must have succeeded.
- A bad `RUNTHERE_ADDRESS` and `agent install --dir` on a file are usage errors, a closed stderr exits 141, `jobs` no longer fails on characters the terminal cannot encode, and `serve`, `pair`, `forget` and `setup` work for a user ID with no name.
- A background service of a Homebrew install now keeps working after `brew upgrade`. For one that 0.1.0 set up, run `runthere service install` once more, with the same options.
- The quick start's command that writes `job.py` works in zsh and sh as well as bash, and the getting started guide has a version for Windows.
- The README and the agent skill name the secret files that are left out, instead of saying that all private keys are.
- The agent skill and the documents keep `--max-wait` on `wait`, and say what to note before running `next`, that a job can itself exit 75 and which command lines exit 125.
- A worker that loses power no longer leaves uploaded files or a finished job's results empty on its disk. `wait -o` on a lost job could then replace a good local file with an empty one. A lost job that had not started offers no files, and from any lost job an empty file does not replace one that has content.
- A `--json` reply for a job whose worker stopped answering no longer reports it as `queued` and never started, or as `running` with no error. It gives the last the worker reported, with an `unreachable` error.
- After Ctrl+C, the `--json` reply of `run` gives the cancelled job as it is then, not `state` `cancelled` beside a `job` still `queued`.
- When a job fails, so that an `-o` path is not there, the error says that the job did not succeed, and `next` no longer leads to an empty list of changed files.
- A `run` or `logs -f` that loses a worker to a power cut no longer prints the end of a line, such as `b finished; it had started`, when it connects again. It says that output was lost and shows how the output now ends.
- `check` no longer calls a worker free while it refuses every job for lack of disk space, the refusal says how much is free and needed, and the limits `check` prints now include the disk kept free, niceness and whether jobs are taken on battery.
- `serve` started while the worker is paused says so.
- A job cancelled because its token was revoked or expired says so in its output.
- With lingering on, as after `service install --boot`, `worker stop`, `worker status` and `service install` say that a stopped worker comes back at the next boot, not at the next login.
- `serve`, `new-token` and `service install` list the addresses of all network interfaces, not only that of the one with the way to the internet, so a second network, or one with no default route, is no longer missed.
- With `serve --docker`, a program that the image does not have is reported as not found, and `serve` warns at the start about an image that is not there yet, a Docker that does not answer, or `--docker-gpus` with no `nvidia-smi`.
- `service install` refuses a memory or CPU limit that cannot be enforced before it asks anything, instead of installing a worker that does not stay running and undoing it.
- A `.runthereignore` that mixes two encodings, as after Windows PowerShell 5.1 adds a line with `>>` to an ASCII or UTF-8 file, now stops the upload with a message. Before, the added line was silently ignored and the file uploaded.
- On a disk that takes names differing in capitals for one, as a Mac's usually does, a `run --workspace` folder now takes the new capitals of a renamed folder, also when something a job made there, such as `__pycache__`, kept it, and a file that a job renamed in capitals only takes the project's again.
- A job's rename that changes only capitals, on a disk that ignores them, is named after a download, where the old name was listed as deleted and the new one not at all. The name here is left as it is.
- The refusal of `--changed` over the size limit no longer says that 200 MB is more than 200 MB.
- The documents and the agent skill say which jobs end as `lost` and which as `cancelled`, that a file a lost job was writing may be cut short, and that `check` lists only a few tools. The skill's recipe for Python packages says what to change in it.
- The documents say that a new job needs 1024 MB of free disk also with `--min-free-mb 0`, what an exit code 125 from Docker means, and that Homebrew on Linux needs a compiler.
- The README's quick start says that Windows needs other lines, and where they are.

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

[0.1.7]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.7
[0.1.6]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.6
[0.1.5]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.5
[0.1.4]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.4
[0.1.3]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.3
[0.1.2]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.2
[0.1.1]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.1
[0.1.0]: https://github.com/ApoorvSaxena0109/runthere/releases/tag/v0.1.0
