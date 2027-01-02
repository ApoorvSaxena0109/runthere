# shellcheck shell=sh
# Shared by each run.sh: throwaway HOMEs, workers on 127.0.0.1, clean-up on exit.
# Uses `runthere` from PATH, or set RUNTHERE_SRC to the src folder of a checkout
# (and PYTHON to the Python to run it with, if not python3).
set -eu
# A template, because macOS's plain mktemp does not look at TMPDIR.
T=$(mktemp -d "${TMPDIR:-/tmp}/runthere.XXXXXX")
PY=${PYTHON:-python3}
PIDS=""
cleanup() {
  status=$?
  for p in $PIDS; do kill "$p" 2>/dev/null || true; wait "$p" 2>/dev/null || true; done
  rm -rf "$T"
  exit $status
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
if [ -n "${RUNTHERE_SRC:-}" ]; then
  PYTHONPATH=$(cd "$RUNTHERE_SRC" && pwd)
  export PYTHONPATH PYTHONDONTWRITEBYTECODE=1
  rt() { "$PY" -m runthere "$@"; }
else
  command -v runthere >/dev/null || { echo "install runthere or set RUNTHERE_SRC" >&2; exit 1; }
  rt() { runthere "$@"; }
fi
export HOME="$T/client-home" RUNTHERE_HOME="$T/client-home/.runthere"
unset RUNTHERE_TOKEN RUNTHERE_ADDRESS CLAUDE_CONFIG_DIR 2>/dev/null || true
mkdir -p "$HOME"

# start_worker NAME [serve options]: start a worker and pair the client with it.
start_worker() {
  name=$1; shift
  port=$("$PY" -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
  mkdir -p "$T/$name-home"
  # A demo worker: it runs on a battery too, and leaves this computer's sleep alone.
  set -- "$@" --allow-battery --no-keep-awake
  # exec, so that $! is the worker itself and clean-up really stops it
  if [ -n "${RUNTHERE_SRC:-}" ]; then set -- "$PY" -u -m runthere serve "$@"
  else set -- runthere serve "$@"; fi
  HOME="$T/$name-home" RUNTHERE_HOME="$T/$name-home/.runthere" PYTHONUNBUFFERED=1 \
    sh -c 'exec "$@"' sh "$@" --bind 127.0.0.1 --port "$port" >"$T/$name.log" 2>&1 &
  PIDS="$PIDS $!"
  # One process waits, not a shell loop: dash can miss the end of a short command it
  # started (seen with 0.5.12, in Ubuntu 24.04) and then waits for it for ever.
  code=$("$PY" -c '
import re, sys, time
end = time.monotonic() + 30
while time.monotonic() < end:
    found = re.search("Pairing code: *([A-Z0-9-]+)\\s", open(sys.argv[1]).read())
    if found:
        print(found.group(1))
        break
    time.sleep(0.1)
' "$T/$name.log")
  [ -n "$code" ] || { cat "$T/$name.log" >&2; exit 1; }
  echo "$code" | rt pair --ip 127.0.0.1 --port "$port" --name "$name" >"$T/pair.log" 2>&1 || { cat "$T/pair.log" >&2; exit 1; }
  echo "(worker '$name' started on 127.0.0.1 and paired)"
}

# show CMD...: print a command, run it, print its exit code.
show() {
  cmd="$*"
  case "$cmd" in
    "rt "*) shown="runthere ${cmd#rt }" ;;
    *) shown="$cmd" ;;
  esac
  printf '\n$ %s\n' "$shown"
  rc=0; "$@" || rc=$?
  echo "[exit $rc]"
}
