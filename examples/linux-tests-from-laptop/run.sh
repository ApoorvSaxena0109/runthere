#!/bin/sh
# An agent's edit-test loop, with tests run by the worker. Loopback only.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker box
cd "$T/project" || exit
show rt run --json --max-wait 60 -- python3 -m unittest -v
sed -i.bak 's/n <= 1024:.*/n < 1024:/' sizes.py && rm sizes.py.bak
echo; echo "(sizes.py fixed on the client)"
show rt run --max-wait 60 -- python3 -m unittest -v
