# Security policy

## Reporting a vulnerability

Please [report it privately](https://github.com/ApoorvSaxena0109/runthere/security/advisories/new) (sign in to GitHub first), not in a public issue or pull request. Include the version (`runthere --version`), the operating systems, and the steps that show the problem. Remove real tokens and pairing codes.

## Supported versions

Only the newest version is supported. Fixes go into the `main` branch and the next release.

## What to know before using it

runthere exists to run commands sent from another machine.

- **A token is permission to run code on the worker.** Treat it like an SSH private key.
- **Without `serve --docker` there is no sandbox:** a job can do anything the worker's user can.
- Traffic is encrypted with TLS, and the client accepts only the worker certificate named in its token.
- The worker is made for a trusted network, a VPN or an SSH tunnel, not for the open internet.
- The owner of the worker can see and stop what runs there with `runthere worker status`, `pause`, `cancel`, `stop` and `log`. Without `--docker`, a job can get round them.
- Nothing keeps running unless the owner asks: `runthere service install` adds a background worker after a yes on that machine, and `runthere service remove` takes it away.
- There has been no outside security audit.

The full account of what is protected, what is not, and what is stored where is in [docs/security.md](docs/security.md).
