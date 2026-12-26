#!/bin/sh
# Start a job, hang up the client as a closed terminal would, come back. Loopback only.
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=../common.sh
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker box
cd "$T/project" || exit

printf '\n$ runthere run -- python3 sweep.py     (terminal closed after step 3)\n'
if [ -n "${RUNTHERE_SRC:-}" ]; then "$PY" -m runthere run -- python3 sweep.py >"$T/client.log" 2>&1 &
else runthere run -- python3 sweep.py >"$T/client.log" 2>&1 & fi
client=$!
for _ in $(seq 600); do
  grep -q '^step 3/12' "$T/client.log" && break
  sleep 0.1
done
kill -HUP $client
wait $client 2>/dev/null && rc=0 || rc=$?
cat "$T/client.log"
echo "[client gone, exit $rc]"
id=$(sed -n 's/^runthere: job \([0-9a-f]*\) on .*/\1/p' "$T/client.log")
show rt jobs
show rt wait "$id" -o out/ --tail 3
show cat out/best.json

echo; echo "--- leaving on purpose ---"
rm -r out
id=$(rt run --detach -- python3 sweep.py 2>/dev/null)
echo "\$ runthere run --detach -- python3 sweep.py"; echo "$id"
show rt wait "$id" --max-wait 3 --tail 2
show rt wait "$id" -o out/ --tail 1
