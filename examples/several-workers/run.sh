#!/bin/sh
# Run the same small test on two paired workers using --host. Loopback only.
here=$(cd "$(dirname "$0")" && pwd)
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker alpha
start_worker beta
cd "$T/project"
show rt hosts
show rt check
show rt run --host alpha --max-wait 60 -- python3 -m unittest -v
show rt run --host beta --max-wait 60 -- python3 -m unittest -v
