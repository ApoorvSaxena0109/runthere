# Reuse a Python virtual environment

Run `sh examples/python-venv-cache/run.sh` from the checkout. It starts a local worker
and sends two jobs using the same pairing. The client builds a tiny wheel with the
standard library. The first job installs it with `pip --no-index` into a virtual
environment under `$RUNTHERE_CACHE`. The second job imports the same package without
reinstalling it.

```text
Created the cached virtual environment
answer: 42
[exit 0]
Reusing the cached virtual environment
answer: 42
[exit 0]
```

The worker needs Python with `venv` and `ensurepip`. On Debian or Ubuntu, install
`python3-venv` if those modules are missing. The script marks the environment as
ready only after pip succeeds, so the next run will retry an interrupted setup.
