# Contributing to runthere

Bug reports, fixes and documentation improvements are welcome. For anything larger than a small fix, open an issue first so that we can agree on the approach before you write it. By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Contributions are released under the project's [Apache License 2.0](LICENSE).

Do not report security problems in an issue or a pull request. See [Reporting security problems](#reporting-security-problems).

## Contents

- [Get a working copy](#get-a-working-copy)
- [Run the tests](#run-the-tests)
- [Try it on one computer](#try-it-on-one-computer)
- [Where things are](#where-things-are)
- [The website](#the-website)
- [Translations](#translations)
- [Type and shell checks](#type-and-shell-checks)
- [What makes a good change](#what-makes-a-good-change)
- [Pull requests](#pull-requests)
- [Releases](#releases)
- [Reporting security problems](#reporting-security-problems)

## Get a working copy

You need git and Python 3.9 or newer, on Linux or macOS. On Windows only the client runs. To send a pull request, fork the repository on GitHub and clone your fork instead.

```bash
git clone https://github.com/ApoorvSaxena0109/runthere.git
cd runthere
```

Then install it in editable mode, with uv or with pip.

With uv:

```bash
uv venv
source .venv/bin/activate
uv pip install -e .
```

With pip. On Debian and Ubuntu you may first need `sudo apt install python3-venv`:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

Do not skip the pip upgrade: old versions of pip cannot install this project in editable mode.

With the environment active, `runthere` and `python -m runthere` run the code in `src/`. Restart `runthere serve` after changing code that the worker runs.

## Run the tests

On Windows, run the same command as the Windows CI job from the repository root. It includes the Windows suite and client checks that can run without a local worker.

```powershell
python -m unittest discover -s tests -p "test_windows.py" -v
```

On Linux or macOS, run the full suite from the repository root.

```bash
python -m unittest discover -s tests
```

Add `-v` to see each test, or `-k cancel` to run only the tests with `cancel` in their name. The tests start real workers on 127.0.0.1 and keep runthere's files in temporary folders. The whole run takes several minutes; `python tools/run_tests.py` runs the same test files side by side, as CI does, and finishes much sooner.

## Try it on one computer

runthere keeps its certificate, tokens and saved workers in `~/.runthere`. Set `RUNTHERE_HOME` to use another folder, so that trying your changes does not touch your real set-up. The folders below are inside the repository, and git ignores `.runthere/`.

Open two terminals in the repository. In the first, start a worker:

```bash
source .venv/bin/activate
export RUNTHERE_HOME="$PWD/.runthere/worker"
runthere serve --bind 127.0.0.1 --port 7799
```

In the second, pair a client with it. `pair` asks for the pairing code shown in the first terminal, so paste this block on its own:

```bash
source .venv/bin/activate
export RUNTHERE_HOME="$PWD/.runthere/client"
unset RUNTHERE_TOKEN RUNTHERE_ADDRESS
runthere pair --ip 127.0.0.1 --port 7799
```

Then run something on the worker:

```bash
runthere check
mkdir -p .runthere/demo
echo 'print("hello from the worker")' > .runthere/demo/hello.py
runthere run --dir .runthere/demo -- python3 hello.py
```

When you are done, press Ctrl+C in the first terminal, close both, and remove the `.runthere` folder in the repository.

`RUNTHERE_HOME` does not cover `runthere agent install`, which writes the instructions for AI agents under your home folder. When you test it, pass `--dir` with a scratch folder.

## Where things are

| In `src/runthere/` | What is in it |
|---|---|
| `cli.py` | Commands, options, messages and exit codes |
| `hosts.py`, `reach.py` | Saved workers, pairing identity and finding a worker after an address change |
| `route.py` | Choosing which of a worker's addresses to pair with, Tailscale only where it can work, and saying why none answered |
| `remote.py` | Setting up a worker over SSH |
| `client.py` | Pairing and requests to a worker over a certificate-pinned connection |
| `server.py` | The HTTPS API that `runthere serve` provides |
| `jobs.py`, `processes.py` | The job queue on the worker, and finding and stopping a job's processes |
| `auth.py`, `security.py` | Pairing codes, tokens and TLS certificates |
| `access.py` | Token lifetimes and renewal |
| `awake.py` | Keeping the worker awake while jobs run |
| `wake.py` | Waking a sleeping worker: the Wake-on-LAN packet, where to send it, and waiting for the worker |
| `limits.py` | Owner-defined limits on jobs |
| `owner.py` | Local worker status, logs and queue controls |
| `cleanup.py` | Freeing worker storage and resetting a worker |
| `service.py` | Installing, checking and removing the background service |
| `workspace.py` | Reusing a project directory between jobs |
| `manifest.py` | What a project consists of: ignore rules, path checks, scanning |
| `upload.py`, `blobs.py` | Sending a project to the worker, and the worker's store of file contents |
| `results.py`, `download.py` | What a job changed, and writing results on the client safely |
| `records.py` | What the client remembers about each job |
| `check.py`, `system.py`, `tools.sh` | `runthere check`: facts about each machine |
| `report.py` | The `--json` output and the next command it suggests |
| `agent.py`, `SKILL.md` | Installing the instructions for AI agents, and the instructions |
| `mcp.py` | `runthere mcp`: the tools for coding agents that speak the Model Context Protocol |
| `store.py` | Files under `RUNTHERE_HOME` |
| `portable.py` | What differs between Windows and the other systems |

The instructions for AI agents exist twice. Edit `src/runthere/SKILL.md`, then copy it over `skills/runthere/SKILL.md`: a test in `tests/test_docs.py` fails if the two differ.

Tests are in `tests/`. User documentation is in `README.md` and `docs/`; translations of `README.md` are in `i18n/`.

## The website

The website is built by `website/build.py` and published by `.github/workflows/pages.yml` when `main` changes. Its documentation pages are made from the Markdown files, so edit those, not the site. The front page is `website/templates/home.html`; its install commands, status note, everyday commands and safety rules come from `README.md`, so keep those headings. The build also writes `llms.txt`, an index of the Markdown documents for language models, from the README's opening paragraph and status note.

Building the website needs Python 3.11 or newer. The rest of runthere still supports Python 3.9.

```bash
python -m pip install -r website/requirements.txt
python -m unittest discover -s website
python website/build.py --strict
python -m http.server --directory _site
```

The terminal examples on the front page are recorded from the program itself, with invented host names. After a change to what runthere prints, record them again on Linux with `python3 website/demo/capture.py`.

## Translations

`README.md` is translated into the files in `i18n/`. The English text is authoritative: where a translation says something else, the translation is wrong. You do not have to translate your change to the README.

```bash
python i18n/check_translations.py
```

This lists the translations made from an older English text, which is a warning and does not fail CI. It fails when a translation shows a command, code block or link that the English does not have. So if you change or remove one of those in `README.md`, copy the change into each file in `i18n/` and leave its first line as it is.

To see what changed in the English since one translation was made, run `python i18n/check_translations.py --diff es` (replace `es` with `zh-TW`, `zh-CN` or `ja`). It prints that difference, says when the translation is current, and explains if the matching README version is missing from local Git history. In a shallow clone, fetch more history and try again.

To write or update a translation:

1. Translate the whole of the current `README.md` into `i18n/README.<language>.md`: the text and the headings, with the same number and levels of headings in the same order.
2. Copy code blocks and text in backticks exactly, comments and example output included. Keep every link target; only links to a heading of the same page (`#...`) change, to the anchor of the translated heading.
3. Make the first line the output of `python i18n/check_translations.py --header`, and run `python i18n/check_translations.py --fix-bars`, which writes the language bar under it.
4. Run `python i18n/check_translations.py --strict`. It must report nothing about your language.

A new language is one more entry in `LANGUAGES` in `i18n/check_translations.py`, one more file, and `--fix-bars`.

## Type and shell checks

CI also checks the types of some modules, lints the Python code for unused names and similar mistakes, and lints the shell scripts. To run the type check as the `typecheck` job does, in your environment:

```bash
python -m pip install mypy==1.19.1
python -m mypy src/runthere/access.py src/runthere/records.py src/runthere/report.py src/runthere/store.py
```

With uv, use `uv pip install` for the first line. CI runs it with Python 3.9.

To lint the Python code as the `package` job does:

```bash
python -m pip install ruff==0.15.7
python -m ruff check
```

For the shell scripts, install [ShellCheck](https://www.shellcheck.net/) and run what the `package` job runs:

```bash
shellcheck -s sh src/runthere/tools.sh
shellcheck -x -P SCRIPTDIR install.sh examples/common.sh examples/*/run.sh
```

## What makes a good change

- It solves one problem and is as small as it can be.
- A bug fix comes with a test that fails without it, and new behaviour comes with tests.
- The client does not trust the worker, and the worker does not trust a job's files. A change to pairing, tokens, TLS, uploads or downloads needs a test for the hostile case.
- It works with Python 3.9, on Linux and macOS (the client on Windows too), and adds no dependency.
- A job's output goes to stdout and runthere's own messages go to stderr. With `--json`, stdout holds exactly one JSON object. Scripts and agents rely on this and on the exit codes.
- A change that users can see updates `README.md` or `docs/` and adds a line to `CHANGELOG.md`. A test checks that links, anchors and the commands shown in the documents are valid.
- Any performance number in it is one you measured, and you say how.

Out of scope for now: splitting one job across several workers, and keyboard input to jobs. Discuss these, and a Windows worker, in an issue before writing code.

## Pull requests

Create a branch from `main` in your fork and open a pull request against `main`. Say what changes, why, and how you tested it, including the operating system. CI runs the tests on Linux and macOS with each supported Python version, runs the client's tests on Windows, checks types (the `typecheck` job), lints the Python code, and builds and checks the package, shell scripts included. All of it has to pass. On your first pull request from a fork, CI does not start until a maintainer approves it; until then it shows as waiting for approval, which does not mean that anything is wrong.

## Releases

For maintainers. Pushing a tag such as `v0.1.0` runs `.github/workflows/release.yml`. It refuses a tag that does not match the version, or a version without a dated changelog entry; runs all of CI; creates a GitHub release with the wheel, the source archive and `SHA256SUMS`; and, if switched on, publishes the same files to PyPI.

### Set up once

For publishing to PyPI, which uses [trusted publishing](https://docs.pypi.org/trusted-publishers/), so no token is stored anywhere:

1. On PyPI, add a trusted publisher. Before the first upload it is a "pending" publisher, which does not reserve the name.

   | Field | Value |
   |---|---|
   | PyPI project name | `runthere` |
   | Owner | `ApoorvSaxena0109` |
   | Repository name | `runthere` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

2. On GitHub, under Settings > Environments, create the environment `pypi`. Adding a required reviewer there makes each upload wait for approval.
3. Switch publishing on by setting the repository variable `PUBLISH_TO_PYPI` to `true` (Settings > Secrets and variables > Actions > Variables). Without it the workflow only makes the GitHub release.

For the website, set Settings > Pages > Source to "GitHub Actions".

### Each release

1. Set the version in `pyproject.toml` and `src/runthere/__init__.py`. It is also written by hand in the places below, and `tests/test_release.py` fails until they agree:
   - the status note and the sample output in `README.md` and in each `i18n/README.<language>.md`;
   - `docs/assets/demo.svg` and `docs/assets/demo-tailscale.svg` (the second is a recording of a real run, so record it again rather than edit it);
   - `examples/several-workers/README.md`;
   - `.github/ISSUE_TEMPLATE/bug_report.yml`;
   - `.claude-plugin/plugin.json`, and `server.json` twice;
   - the recordings in `website/demo/` (step 3).
2. In `CHANGELOG.md`, head the entry `## [X.Y.Z] - YYYY-MM-DD` and add its link at the end of the file. Write links inside the entry in full, because the entry becomes the release notes.
3. If the output of the program changed, the version included, record the website's examples again with `python3 website/demo/capture.py`.
4. Merge to `main` and wait until CI passes there.
5. Tag that commit and push the tag:

   ```bash
   git tag -a vX.Y.Z -m "runthere X.Y.Z"
   git push origin vX.Y.Z
   ```

6. Check the release page, then install the new version somewhere clean and run `runthere --version`.
7. Not for a release candidate or dev version: in `ApoorvSaxena0109/homebrew-tap`, set `url` and `sha256` in `Formula/runthere.rb` to those of the new sdist (the `.tar.gz`; its hash is in the release's `SHA256SUMS`), push, and check that "Test formula" passes.

8. Once PyPI has it, publish `server.json` to the [MCP Registry](https://modelcontextprotocol.io/registry/quickstart) with `mcp-publisher login github` and `mcp-publisher publish`. It checks the `mcp-name` line at the end of `README.md`.

If only the PyPI job fails, fix the cause and re-run the failed jobs. A version uploaded to PyPI cannot be replaced, and if `PUBLISH_TO_PYPI` was not set when the tag was pushed, publish with the next version.

## Reporting security problems

Report vulnerabilities through [GitHub's private report form](https://github.com/ApoorvSaxena0109/runthere/security/advisories/new). [SECURITY.md](SECURITY.md) says what to include.
