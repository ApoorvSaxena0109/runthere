#!/bin/sh
# Reuse a Python environment across two jobs, without downloading anything.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
export TMPDIR="$T/tmp"
mkdir -p "$T/project" "$TMPDIR"
cp "$here/install.sh" "$T/project/"
"$PY" "$here/make_wheel.py" "$T/project"
start_worker box
cd "$T/project" || exit
for attempt in 1 2; do
  printf '\n$ runthere run --max-wait 60 -- sh install.sh (run %s)\n' "$attempt"
  rt run --max-wait 60 -- sh install.sh
  echo '[exit 0]'
done
