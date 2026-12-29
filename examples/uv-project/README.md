# Run a `uv` project with a lock file

Run a project managed with [uv](https://docs.astral.sh/uv/) and `uv.lock` on a worker, placing
`UV_CACHE_DIR` and `UV_PROJECT_ENVIRONMENT` inside `$RUNTHERE_CACHE` so later runs reuse the cached
environment instead of recreating it every time.

`uv` must be installed on the worker machine.

```sh
sh examples/uv-project/run.sh
```

## Sample output

```text
(worker 'box' started on 127.0.0.1 and paired)

$ runthere run --max-wait 60 -- sh -c mkdir -p "$RUNTHERE_CACHE/tmp" && TMPDIR="$RUNTHERE_CACHE/tmp" UV_CACHE_DIR="$RUNTHERE_CACHE/uv-cache" UV_PROJECT_ENVIRONMENT="$RUNTHERE_CACHE/uv-venv" uv run --frozen --offline python main.py
Using CPython 3.12.16 interpreter at: /opt/pyenv/versions/3.12.16/bin/python3
Creating virtual environment at: /tmp/tmp.nIfyaYoptW/box-home/.runthere/server/cache/60f7e30b/uv-venv
python: 3.12.16
venv: /tmp/tmp.nIfyaYoptW/box-home/.runthere/server/cache/60f7e30b/uv-venv
result: 55
[exit 0]

$ runthere run --max-wait 60 -- sh -c mkdir -p "$RUNTHERE_CACHE/tmp" && TMPDIR="$RUNTHERE_CACHE/tmp" UV_CACHE_DIR="$RUNTHERE_CACHE/uv-cache" UV_PROJECT_ENVIRONMENT="$RUNTHERE_CACHE/uv-venv" uv run --frozen --offline python main.py
python: 3.12.16
venv: /tmp/tmp.nIfyaYoptW/box-home/.runthere/server/cache/60f7e30b/uv-venv
result: 55
[exit 0]
```
