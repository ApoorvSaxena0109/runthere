# Run builds and tests on a worker from VS Code

Copy [`.vscode/tasks.json`](.vscode/tasks.json) into your project's `.vscode/` folder to run
commands on your paired `runthere` worker from VS Code's **Terminal → Run Task...** menu (or
**Run Build Task** / **Run Test Task**).

## What the tasks do

- **`runthere: run tests on the worker`** uploads `${workspaceFolder}` and runs `python3 -m unittest -v` on the worker.
- **`runthere: build on the worker and fetch the result`** uploads `${workspaceFolder}`, runs `make build` on the worker, and downloads `dist/` back into your workspace using `-o dist/`.

## Adapting for your project

1. Replace the command after `"--"` in `"args"` with your own test or build command (for example, `["pytest", "-q"]`, `["cargo", "test"]`, or `["npm", "run", "build"]`).
2. Change `"-o", "dist/"` to the file or folder your build produces, or pass `"--changed"` to fetch every added or modified file when the build succeeds.
3. Add `"--host", "worker-name"` before `"--"` if you have paired more than one worker and do not want the default.
4. On Windows, remember that the command after `"--"` runs on the Linux or macOS worker, so use `/` in paths inside that command and prefer passing `"args"` as an array (as in `.vscode/tasks.json`) so PowerShell 5.1 does not mangle quotes. See the [Windows notes](../../docs/getting-started.md#windows).

## Paths and problem matchers

Compiler and test tools that print **relative paths** (such as `src/main.c:12:5: error: ...` or `tests/test_app.py:42`) resolve against `${workspaceFolder}` cleanly, so built-in relative matchers such as `$gcc`, `$rustc`, and `$tsc` jump to the right local file.

Messages that include **absolute paths** point into the job folder on the worker (for example `/home/user/.runthere/server/jobs/<id>/work/src/main.c`), which does not exist at that path on your local machine. Built-in matchers cannot map that worker path back to `${workspaceFolder}` automatically:

- Pass relative paths to your compiler or test runner where possible (for example `pytest --tb=short` or `make` from the project root).
- Otherwise leave `"problemMatcher": []` or define a custom matcher with `"fileLocation": ["relative", "${workspaceFolder}"]` that strips the worker's `.../work/` prefix.

Tested on Linux (`runthere run --dir <workspace> ...` against a local loopback worker).
