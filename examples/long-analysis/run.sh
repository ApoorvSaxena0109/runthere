#!/bin/sh
# Run a CSV analysis, fetch its result folder, then repeat without re-uploading the data.
here=$(cd "$(dirname "$0")" && pwd)
. "$here/../common.sh"
cp -r "$here/project" "$T/project"
start_worker box
cd "$T/project"

printf '\n$ runthere run --workspace --detach -o results/ -- python3 analyse.py\n'
job=$(rt run --workspace --detach -o results/ -- python3 analyse.py)
echo "submitted job $job"
show rt wait "$job" -o results/
show cat results/summary.json

printf 'data/\n' > .runthereignore
printf '\n$ runthere run --workspace --detach -o results/ -- python3 analyse.py\n'
job=$(rt run --workspace --detach -o results/ -- python3 analyse.py)
echo "submitted job $job (data/ left out; worker workspace retained)"
show rt wait "$job" -o results/
show cat results/summary.json
