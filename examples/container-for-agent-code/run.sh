#!/bin/sh
# The same script on a plain worker and on a --docker worker. Loopback only.
# Needs Node.js on this computer and the node:20-alpine image already pulled.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
docker image inspect node:20-alpine >/dev/null 2>&1 || { echo "first: docker pull node:20-alpine" >&2; exit 1; }
node=$(command -v node) || { echo "Node.js is needed for the plain worker" >&2; exit 1; }
node_dir=$(dirname "$node")
export PATH="$node_dir:$PATH"
cp -r "$here/project" "$T/project"
# The real HOME is replaced by a temporary one, so docker uses its default settings.
start_worker plain
start_worker boxed --docker node:20-alpine --docker-network none
cd "$T/project" || exit
canary="$T/not-part-of-the-project.txt"
for host in plain boxed; do
  echo "keep me" > "$canary"
  export CANARY="$canary"
  show rt run --host $host --env CANARY -o report.txt -- node cleanup.js
  if [ -f "$canary" ]; then echo "on the worker: the file is still there"
  else echo "on the worker: the file is GONE"; fi
  rm -f report.txt
done
