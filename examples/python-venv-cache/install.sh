#!/bin/sh
set -eu

environment="${RUNTHERE_CACHE:?run this script on a worker}/python-venv-example-v1"
if [ ! -f "$environment/.ready" ]; then
  if ! python3 -m venv "$environment"; then
    echo 'Could not create a venv. On Debian or Ubuntu, install python3-venv on the worker.' >&2
    exit 1
  fi
  "$environment/bin/python" -m pip install --no-index --no-deps --disable-pip-version-check \
    ./runthere_example-1.0-py3-none-any.whl
  touch "$environment/.ready"
  echo "Created the cached virtual environment"
else
  echo "Reusing the cached virtual environment"
fi
"$environment/bin/python" -c 'from runthere_example import answer; print(f"answer: {answer}")'
