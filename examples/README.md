# Examples

Each folder has a small sample project, a `run.sh` that runs the whole thing on one computer over
loopback, and the output it gave.

- [Tests on your Linux box](linux-tests-from-laptop/): edit here, run the tests there, act on the JSON and exit code.
- [Incremental build](incremental-build/): change one input and let `make` reuse the other output on the worker.
- [A long job](long-job/): close the terminal, come back for the output and the result files.
- [Long data analysis](long-analysis/): run a CSV analysis on the worker and fetch its results folder.
- [Agent-written code in a container](container-for-agent-code/): a `--docker` worker without network. Needs Docker and Node.js.
- [Several workers](several-workers/): pair with two workers and run the same test on each with `--host`.
- [A `uv` project with a lock file](uv-project/): run `uv run` with `UV_CACHE_DIR` and `UV_PROJECT_ENVIRONMENT` under `$RUNTHERE_CACHE`. Needs `uv` on the worker.
- [A reusable Python virtual environment](python-venv-cache/): install a small local wheel once and reuse it from `$RUNTHERE_CACHE`.
- [VS Code tasks](vscode-tasks/): `.vscode/tasks.json` to run tests and fetch build outputs from a worker.

`common.sh` is shared: it starts throwaway workers on 127.0.0.1, pairs with them and cleans up.
