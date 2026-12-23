# Security

runthere exists to run commands sent from another machine. Treat a token like an SSH private key.

## How access is protected

| Risk | Protection |
|---|---|
| Eavesdropping | All traffic uses TLS 1.2 or newer. |
| Impersonating the worker | The token carries the worker certificate's SHA-256 fingerprint. The client checks it before sending anything. |
| Interception during pairing | The code is never sent. Each side proves it knows the code with a slow hash bound to the worker's certificate, so a relayed proof fails. |
| Guessing the code | 8 characters from a 32-character alphabet, single use, 10-minute lifetime, cancelled after 5 wrong attempts. |
| Stolen worker files | Only hashes of tokens are stored on the worker. |
| Lost token | Tokens expire after 30 days by default. `runthere revoke` takes effect at once: new requests are refused and the token's jobs are cancelled. `revoke --all` also cancels a pairing code that has not been used. |
| Hostile uploads and downloads | Links, special files, absolute paths and `..` are rejected in both directions. Contents are checked against their SHA-256, request sizes are limited, and one token cannot read or detect another's files. |
| A job that plants links or pipes to get at the worker's files | The worker opens a job's files one folder at a time without following links, and serves regular files only. |
| A job or worker that tries to overwrite your files | The client checks every path and content the worker sends. It writes only inside the destination, leaves a file that differs locally unless it is what you uploaded for the job, what runthere last wrote there, or a file the job created that you named, in the folder you sent the job from, and have not touched since (on a machine with no record of the upload it has to take the worker's word for what the job started from), never writes into `.git`, `.hg` or `.svn`, and writes dotfiles, agent instruction files and key files only when you name them. Deletions are never applied. |
| Leaking the owner's secrets to jobs | Jobs start with a short allowlist of environment variables, without names that look like keys, tokens or passwords. Without `--docker` this prevents accidents only: a job can still read your files and the environment of `runthere serve`. |
| Secrets passed with `--env` | They are kept in memory, not in the job record. With `--docker` they reach the container through a file only you can read, deleted when the job ends, not through the command line. |

## What is **not** protected

- **Without `--docker`, there is no sandbox.** A job can read, change and delete anything your user can, including runthere's own files. Only give tokens to yourself or people you would let log in as you.
- **Downloaded results are untrusted code.** A job can change any file it was given, and `--changed` brings such changes back: a build script or source file you run next runs on your machine. Read the changes first if you do not trust the job.
- **Docker mode is containment, not a guarantee.** Containers share the host kernel and keep network access.
- **Anyone who can run `docker` on the worker is effectively root there.** Jobs never get the Docker socket, but the worker's user holds that power.
- **Stopping a job's processes has limits without Docker.** When a job ends, is cancelled, times out, has its token revoked or `serve` stops, runthere kills everything in the job's session, including other process groups. On Linux it also finds processes that left the session but kept the job's environment. A process that detaches and clears its environment survives, and on macOS so does any process that starts its own session.
- **A killed or crashed `serve` cannot stop anything.** Its jobs keep running until `serve` is started again, which stops them. On macOS it finds them only while the job's first process is still running.
- **Command-line arguments are visible to other users of a machine.** This covers a pairing code given with `--code`, a token given to `login` and `--env KEY=VALUE`. Leave the code or token out to be asked for it (or pipe it in), and use `--env KEY` for secrets. A job's own command and arguments are visible on the worker.
- **A job's output is stored as it is.** A job that prints a secret leaves it in the log until the job is removed. Docker also shows a running container's environment to anyone who can use `docker`.
- **Anyone who can reach the port can use up the 5 pairing attempts** and force you to create a new code.

## Recommendations

- Keep the port on a trusted network, a VPN or an SSH tunnel. Do not forward it from your router to the internet.
- Use `--bind 127.0.0.1` when only the tunnel needs access.
- Prefer `--docker` if anyone else, including an autonomous agent, holds a token.
- Stop `runthere serve` when you are not using it.

## Reporting a vulnerability

Please [report it privately](https://github.com/ApoorvSaxena0109/runthere/security/advisories/new) rather than opening a public issue.
