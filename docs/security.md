# Security model

runthere exists to run commands sent from another machine. **Treat a token like an SSH private key.**

## Contents

- [Who is trusted](#who-is-trusted)
- [How access is protected](#how-access-is-protected)
- [What is not protected](#what-is-not-protected)
- [The background service](#the-background-service)
- [What is stored where](#what-is-stored-where)
- [Privacy](#privacy)
- [Limits on connections and requests](#limits-on-connections-and-requests)
- [Recommendations](#recommendations)
- [If a token leaks](#if-a-token-leaks)

## Who is trusted

- **A token holder** may run any command on the worker. Without `--docker`, that is everything the worker's user can do.
- **The network** is not trusted. Traffic is encrypted and the worker's certificate is pinned.
- **The worker**, seen from the client, is only partly trusted. It runs your code and you take its results, but it should not be able to write wherever it likes on the client.
- **A job's files**, seen from the worker, are not trusted.

## How access is protected

| Risk | Protection |
|---|---|
| Eavesdropping | All traffic uses TLS 1.2 or newer. |
| Impersonating the worker | The token carries the SHA-256 fingerprint of the worker's certificate. The client checks it before sending anything, at every address it tries: the saved spares, a `.local` name anybody on the network can answer for, and each address `runthere find` searches. |
| Interception during pairing | The code is never sent. Each side proves it knows the code with a slow hash bound to the worker's certificate, so a relayed proof fails. |
| Guessing the code | 8 characters from a 32-character alphabet, single use, 10-minute lifetime, cancelled after 5 wrong attempts. |
| Stolen worker files | Only hashes of tokens are stored on the worker. |
| Lost token | A token from pairing ends after 30 days without use, and at the latest 180 days after pairing (`--token-days`, `--max-days`, `--no-renew`). One from `new-token` ends on its date, 30 days by default. `runthere revoke` takes effect at once: new requests are refused and the token's jobs are cancelled. Connections it still has open are closed a few seconds later. `revoke --all` also cancels a pairing code that has not been used. |
| Hostile uploads and downloads | Links (on Windows, junctions too), special files, absolute paths and `..` are rejected in both directions. A Windows client also refuses names that mean something else there, such as backslashes, drive letters, hidden streams and device names. Contents are checked against their SHA-256, request sizes are limited, and one token cannot read or detect another's files or jobs, except that a computer which [pairs again](reference.md#pairing-again-from-the-same-computer) keeps those of its earlier token. |
| A job that plants links or pipes to get at the worker's files | The worker opens a job's files one folder at a time without following links, and serves regular files only. |
| A job or worker that tries to overwrite your files | The client checks every path and content the worker sends. It writes only inside the destination, leaves a file that differs locally unless it is what you uploaded for the job, what runthere last wrote there, or a file the job created that you named, in the folder you sent the job from, and have not touched since (on a machine with no record of the upload it has to take the worker's word for what the job started from), never writes into `.git`, `.hg` or `.svn`, and writes dotfiles, agent instruction files and key files only when you name them. Deletions are never applied. |
| Leaking the owner's secrets to jobs | Jobs start with a short allowlist of environment variables, without names that look like keys, tokens or passwords. Without `--docker` this prevents accidents only: a job can still read your files and the environment of `runthere serve`. |
| A job you would not have allowed | Without more, a paired computer can run any command. With [`runthere serve --approve`](reference.md#approving-jobs) no job starts until you agreed to that one on the worker. |
| A wake packet | `runthere wake` sends a Wake-on-LAN packet by UDP broadcast. It holds only the worker's MAC address, is not secret and carries no token, and anyone on that network can send one: all it can do is wake a computer, which still needs a token. The worker tells its MAC addresses only to a client that pairs, in the pairing reply over the pinned TLS connection. |
| Work you did not expect | `runthere worker status` shows tokens and running jobs, `pause`, `cancel` and `stop` act on them, and `runthere worker log` records pairings and jobs. Text from clients is stripped of terminal control sequences before these show it. |
| Secrets passed with `--env` | They are kept in memory, not in the job record. With `--docker` they reach the container through a file only you can read, deleted when the job ends, not through the command line. |

`runthere setup user@host` changes another machine only through your own SSH login, which can already do more than runthere can. It shows what it will do and needs a typed `yes`, the background service asks again, and the pairing code it opens lasts two minutes and is used at once, without being shown.

## What is not protected

- **Without `--docker`, there is no sandbox.** A job can read, change and delete anything your user can, including runthere's own files, and it can create new tokens. Only give tokens to yourself or people you would let log in as you.
- **The owner's controls and log are ordinary files.** Without `--docker` a job can lift a pause, approve or cancel other jobs, stop the worker, or rewrite or delete the log. `pause`, `resume`, `approve` and `stop` refuse to run inside a job, which only prevents accidents. The log blanks what looks like a secret in a command line, but cannot know every shape.
- **A stolen paired token that is being used stays valid up to its latest date**, because each use renews it. Revoke it if you suspect a leak. `runthere tokens` shows when and from which address each token was last used (recorded at most once an hour; through a tunnel the address is 127.0.0.1). Use `--no-renew` for a fixed end date.
- **Expiry follows the worker's clock.** Setting it back can make a token that ran out work again; revoking does not depend on the clock.
- **Limits on a job are not a sandbox.** By default a job's output is capped, it runs at low priority, it is stopped when the disk is nearly full and none starts on battery. A container may have at most 10000 processes. Time, disk, memory and CPU caps are there [if the owner asks](reference.md#limits-on-jobs); disk use is only checked every few seconds, and without `--docker` a job can get around any of them.
- **Downloaded results are untrusted code.** A job can change any file it was given, and `--changed` brings such changes back: a build script or source file you run next runs on your machine. Read the changes first if you do not trust the job.
- **A dishonest worker can change your uploaded files.** It can claim a job modified a file that you have not touched, and `-o` or `--changed` would then replace it.
- **Docker mode is containment, not a guarantee.** Containers share the host kernel, and keep network access unless the worker was started with `--docker-network none`.
- **Anyone who can run `docker` on the worker is effectively root there.** Jobs never get the Docker socket, but the worker's user holds that power.
- **Stopping a job's processes has limits without Docker.** When a job ends, is cancelled, times out, has its token revoked or `serve` stops, runthere kills everything in the job's session, including other process groups. On Linux it also finds processes that left the session but kept the job's environment. A process that detaches and clears its environment survives, and on macOS so does any process that starts its own session.
- **A killed or crashed `serve` cannot stop anything.** Its jobs keep running (one that goes on writing output gets a broken pipe, unless `--max-log-mb 0`) until `serve` is started again, which stops them. On macOS it finds them only while the job's first process is still running.
- **Command-line arguments are visible to other users of a machine.** This covers a pairing code given with `--code`, a token given to `login` and `--env KEY=VALUE`. Leave the code or token out to be asked for it (or pipe it in), and use `--env KEY` for secrets. A job's own command and arguments are visible on the worker.
- **A job's output is stored and shown as it is.** A job that prints a secret leaves it in the log until the job is removed, and terminal escape sequences in a job's output reach your terminal. Docker also shows a running container's environment to anyone who can use `docker`.
- **Anyone who can reach the port can disturb the worker.** They can use up the 5 pairing attempts, forcing you to create a new code, or open connections faster than real requests can show their token, so that those are refused for a while. Without a token, holding connections open is not enough: see [the limits](#limits-on-connections-and-requests).

## The background service

`runthere service install` turns the worker into a listener that is there without anyone starting it: at login, or with `--boot` from startup, until `runthere service remove`. No other command installs it. It asks before writing anything (unless given `--yes`), refuses to run as root and, as a guard against accidents rather than a barrier, refuses from inside a job.

- Every live token keeps working, including while you are away. Check `runthere tokens` and revoke what you do not use.
- The service opens no pairing code.
- `--tunnel` keeps the port reachable to every account on that SSH server, all the time.
- The service file holds the names and values of the shell variables jobs may see (such as `PATH`), not names that look like secrets. The command prints which.
- Jobs run as your user, so without `--docker` a job can change or add services of its own, including this one.

## What is stored where

runthere keeps its files in `~/.runthere`, or in `RUNTHERE_HOME`. The folder is readable by its owner only. On a Windows client it is protected by your profile folder's permissions instead: `%USERPROFILE%\.runthere` is readable by you, administrators and the system, and if you point `RUNTHERE_HOME` elsewhere, choose a folder other users cannot read.

| Machine | What is there |
|---|---|
| Worker | The certificate and its private key, hashes of tokens, uploaded project files, job folders and logs, each token's cache folder, and an event log with client labels, addresses and command lines |
| Client | Saved workers with their **tokens in plain text**, the secret that lets a worker recognise this computer again (of use only together with a pairing code), and for each job its worker, project folder and uploaded file hashes |

Finished jobs are deleted after 7 days (`serve --keep-days`), and uploaded files that have not been used for that long are dropped. `serve` removes these when it starts and then hourly. At the same time it removes, once no job of it is unfinished, the cache of a revoked token or of an expired one (for a token from pairing, 30 days after it ran out, so that [pairing again](reference.md#pairing-again-from-the-same-computer) keeps it), and the uploaded files of a revoked token.

A token is a single string that holds the worker's address and port, its certificate fingerprint and a secret.

## Privacy

runthere has no account, no hosted service and no analytics, and it reports nothing to its author. Your project files, commands and job output go only to the worker you run them on, over an encrypted connection, and stay on the two computers as [described above](#what-is-stored-where). A command you run can of course contact other services itself. An AI agent that uses runthere also sees the replies and output that it asks for, and its own provider's terms apply to those.

## Limits on connections and requests

| Limit | Value |
|---|---|
| Connections at once | 64. When all are in use, a new one takes the place of one that has not shown a valid token: the oldest from the address with the most of them |
| Time for a connection to show a valid token or finish pairing | 30 seconds |
| Uploads and result downloads at once, per token | 8 |
| Unfinished jobs, per token | 20 |
| Size of one project | 4096 MB (`serve --max-upload-mb`) |
| Uploaded files kept, per token (shared with the tokens that took over its cache) | Twice the project limit |

## Recommendations

- Keep the port on a trusted network, a VPN or an SSH tunnel. Do not forward it from your router to the internet.
- Use `runthere serve --bind 127.0.0.1` when only the tunnel needs access. With a tunnel, the other users of that server can also reach the forwarded port; they still need a token or a pairing code.
- Use `--docker` if anyone else, including an autonomous agent, holds a token.
- Give each agent its own short-lived token: `runthere new-token --name agent --token-days 7`.
- Stop `runthere serve` when you are not using it, and remove the background service from machines you no longer send work to.

## If a token leaks

1. On the worker, run `runthere revoke --all`. `runthere worker reset` goes further: it also replaces the certificate and deletes every job, cache and uploaded file.
2. If jobs ran that you do not recognise and the worker did not use `--docker`, treat the worker as compromised: check `runthere tokens` again, your scheduled tasks, shell start-up files and SSH `authorized_keys`.
