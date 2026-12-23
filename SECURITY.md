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
| Lost token | Tokens expire after 30 days by default. `runthere revoke` takes effect at once: new requests are refused and the token's jobs are cancelled. |
| Hostile uploads and downloads | Links, special files, absolute paths and `..` are rejected in both directions. Uploaded contents are checked against their SHA-256, request sizes are limited, and one token cannot read or detect another's files. |
| Leaking the owner's secrets to jobs | Jobs receive a short allowlist of environment variables. |

## What is **not** protected

- **Without `--docker`, there is no sandbox.** A job can read, change and delete anything your user can, including runthere's own files. Only give tokens to yourself or people you would let log in as you.
- **Docker mode is containment, not a guarantee.** Containers share the host kernel and keep network access.
- **Anyone who can run `docker` on the worker is effectively root there.** Jobs never get the Docker socket, but the worker's user holds that power.
- **Background processes** are stopped when a job ends, but in non-Docker mode a process that deliberately detaches into a new session can survive.
- **Anyone who can reach the port can use up the 5 pairing attempts** and force you to create a new code.

## Recommendations

- Keep the port on a trusted network, a VPN or an SSH tunnel. Do not forward it from your router to the internet.
- Use `--bind 127.0.0.1` when only the tunnel needs access.
- Prefer `--docker` if anyone else, including an autonomous agent, holds a token.
- Stop `runthere serve` when you are not using it.

## Reporting a vulnerability

Please [report it privately](https://github.com/ApoorvSaxena0109/runthere/security/advisories/new) rather than opening a public issue.
