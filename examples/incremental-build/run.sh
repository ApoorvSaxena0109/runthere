#!/bin/sh
# Build twice on one worker, fetching only the final result.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker box
cd "$T/project" || exit
show rt run --workspace -- make
# macOS's make compares times in whole seconds, so the change has to come a second later.
sleep 1
printf 'Pears\n' > body.txt
echo "(body.txt updated on the client)"
show rt run --workspace -o result.txt -- make
show cat result.txt
