#!/bin/sh
# Run a uv project with a lock file on a worker, reusing the environment in $RUNTHERE_CACHE.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker box
cd "$T/project" || exit
# The single quotes are wanted: the variable is expanded on the worker.
# shellcheck disable=SC2016
show rt run --max-wait 60 -- sh -c 'mkdir -p "$RUNTHERE_CACHE/tmp" && TMPDIR="$RUNTHERE_CACHE/tmp" UV_CACHE_DIR="$RUNTHERE_CACHE/uv-cache" UV_PROJECT_ENVIRONMENT="$RUNTHERE_CACHE/uv-venv" uv run --frozen --offline python main.py'
# The single quotes are wanted: the variable is expanded on the worker.
# shellcheck disable=SC2016
show rt run --max-wait 60 -- sh -c 'mkdir -p "$RUNTHERE_CACHE/tmp" && TMPDIR="$RUNTHERE_CACHE/tmp" UV_CACHE_DIR="$RUNTHERE_CACHE/uv-cache" UV_PROJECT_ENVIRONMENT="$RUNTHERE_CACHE/uv-venv" uv run --frozen --offline python main.py'
