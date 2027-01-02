# Using runthere from AI coding agents

An agent working on a small or busy machine can send heavy commands to a machine you own. This page is for the person setting that up. The instructions the agent itself reads are in [`SKILL.md`](../src/runthere/SKILL.md), which `runthere agent show` prints.

## Contents

- [Set-up](#set-up)
- [The loop an agent follows](#the-loop-an-agent-follows)
- [Why it behaves this way](#why-it-behaves-this-way)
- [Use it from an MCP client](#use-it-from-an-mcp-client)
- [Limiting what an agent can do](#limiting-what-an-agent-can-do)

## Set-up

Do this once. You handle the token; the agent only runs jobs.

**1. Start the worker** on the machine that will do the work:

```bash
runthere serve
```

**2. Install runthere** on the machine where the agent runs (see [Install](../README.md#install)).

**3. Give that machine access**, in one of two ways.

Pair it yourself, so the token is saved there:

```bash
runthere pair
```

Or create a token on the worker and set it in the agent's environment:

```bash
runthere new-token --name build-agent --token-days 7
```

```bash
export RUNTHERE_TOKEN="rt_..."
```

The second suits containers and CI-like set-ups where the token should not be saved to disk (job records are still kept under `RUNTHERE_HOME`).

**4. Tell the agent.**

```bash
runthere agent install
```

This writes the skill to `~/.agents/skills/runthere`, the folder for Codex, Cursor and Gemini CLI, and links it as `~/.claude/skills/runthere` for Claude Code. `--project` does the same inside the current project, and `--dir` writes one copy to another skills folder. For an agent that reads none of these, add the output of `runthere agent show --short` to its instruction file.

In Claude Code the skill can come from this repository's plugin instead, which Claude Code can keep up to date:

```text
/plugin install runthere --marketplace ApoorvSaxena0109/runthere
```

The plugin holds only the instructions: install the `runthere` command as in step 2. Use the plugin or `runthere agent install` for Claude Code, not both, or it lists the skill twice.

Things to ask once it is there:

- "Run the test suite on my other computer and show me only what failed."
- "Train this on my desktop and bring the model back."
- "Compare this laptop with my workers, and build the release on the fastest free one."

If a skills directory is a link to a missing target, the install names the broken link. Repair it or remove it before trying again.

**5. Check.** Start a new agent session so it can read the installed skill. The install command reminds you what to ask next. Paste this to the agent:

```prompt
Run `runthere check`. Then run this project's tests on another machine with runthere and tell me the result.
If this computer is not paired yet, stop and tell me. I will pair it myself.
```

With several workers, pair each with `--name`. Pairings are saved per computer, so each computer an agent runs on pairs with each worker itself. `check` then lists them all, and the agent picks one with `--host NAME`; `check --host NAME` also shows that worker's tools. With `--json`, `job.worker` in the reply of `run` and `wait` names the worker the job is on.

## The loop an agent follows

```bash
runthere check
```

```bash
runthere run --max-wait 90 -o dist/ -- make release
```

If that exits `75`, the job is still running and stderr holds the command to resume it:

```bash
runthere wait <job-id> --max-wait 90 -o dist/
```

The agent repeats `wait` until the exit code is something else. A job can also exit 75 itself, so read the message, or `state` with `--json`.

With `--json` the loop needs no judgement about exit codes: every reply holds `next`, the command to run next, and the agent runs it until it is null ([reference](reference.md#output-for-programs)). It notes `ok`, `error`, `conflicts` and `skipped` of each `run`, `wait` or `pull` reply before running `next`: a `jobs`, `logs` or `check` reply only adds detail and does not repeat them.

If the worker sleeps, a person can wake it with `runthere wake NAME --wait 60`, or the agent's commands can do it first with `--wake` (`runthere run --wake -- ...`). That works only from a computer on the worker's own network, and only if the worker is set up for it: see [The worker is asleep](troubleshooting.md#the-worker-is-asleep). An agent that cannot reach the worker should say so and ask its user, not try again in a loop.

## Why it behaves this way

| Agent constraint | What runthere does |
|---|---|
| Commands are killed after a time limit | `--max-wait` bounds upload, waiting and download together, and the job carries on |
| Output is read as text | Job output only on stdout; runthere's messages on stderr |
| Success is judged by exit code | The job's exit code is passed through; runthere's own failures are 125 |
| No interactive prompts | `run`, `check`, `wait`, `jobs`, `logs`, `pull` and `cancel` never prompt |
| Long logs waste context | `logs --tail N` and `wait --tail N` |
| State may be forgotten between turns | `jobs --json` lists the newest jobs submitted with the token |

A client that is terminated or killed leaves its job running. Only Ctrl+C (SIGINT) cancels it.

## Use it from an MCP client

An agent that speaks the [Model Context Protocol](https://modelcontextprotocol.io), such as Claude Code, Cursor or Codex, can use runthere as tools instead of running commands. `runthere mcp` is the server: it talks to the client over standard input and output, and each tool runs the ordinary command with `--json`, so a job behaves exactly as it does at the command line. Pair this computer with the worker first, as in [Set-up](#set-up); the server uses the same saved workers, and `RUNTHERE_HOME`, `RUNTHERE_TOKEN` and `RUNTHERE_HOST` as the client does.

Claude Code:

```bash
claude mcp add runthere -- runthere mcp
```

To share it with a project, put this in `.mcp.json` in the project folder (`claude mcp add --scope project runthere -- runthere mcp` writes it):

```json
{
  "mcpServers": {
    "runthere": { "command": "runthere", "args": ["mcp"] }
  }
}
```

Cursor, in `.cursor/mcp.json` in the project, or `~/.cursor/mcp.json` for all projects:

```json
{
  "mcpServers": {
    "runthere": { "command": "runthere", "args": ["mcp"] }
  }
}
```

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.runthere]
command = "runthere"
args = ["mcp"]
```

If the client cannot find `runthere`, because it was started without your shell's `PATH`, give the full path that `which runthere` prints as the command.

The tools:

| Tool | Does |
|---|---|
| `runthere_workers` | Lists the saved workers |
| `runthere_check` | Compares this computer with a worker |
| `runthere_run` | Sends the project, runs a command, waits up to `max_wait` seconds, brings back the files named in `outputs` |
| `runthere_jobs` | Lists jobs, or shows one |
| `runthere_wait` | Goes on waiting for a job, and brings back its files |
| `runthere_logs` | Reads the end of a job's output |
| `runthere_pull` | Downloads files from a finished job |
| `runthere_cancel` | Stops jobs |

The command of `runthere_run` is a list of strings, never a shell string. `max_wait` is 60 seconds unless the agent sets it, so a call never hangs for hours. When it runs out, the reply says the job keeps running (the command exits `75`, which is not an error) and gives the `runthere_wait` call that goes on. Every reply is the object that `--json` prints, under [Output for programs](reference.md#output-for-programs), with a short `mcp` entry added. Output is limited to 64 KB a reply. An agent passes the names of environment variables for the job (`env_names`), never their values: the job gets the value from the environment the server runs in, which you can set in the client's configuration of the server (the `env` setting of `.mcp.json` and `.cursor/mcp.json`).

The server answers other calls while one is waiting, so the agent can read a job's log or cancel it meanwhile. If you interrupt a call in the client, the call ends and the job keeps running: `runthere_jobs` finds it, `runthere_cancel` stops it. When the client closes the connection, the server ends within 10 seconds, and jobs keep running then too.

Some clients end a tool call after a minute or so. If yours does, set `max_wait` lower in your instructions to the agent.

To limit what an agent can do, start the server with one or both of these options, in the client's configuration after `runthere mcp`:

```bash
claude mcp add runthere -- runthere mcp --read-only --worker desktop
```

- `--read-only` offers only `runthere_workers`, `runthere_check`, `runthere_jobs`, `runthere_logs` and `runthere_wait`, and `runthere_wait` without downloads. The agent can look, but cannot run, download or cancel.
- `--worker NAME` fixes the worker. The agent cannot choose another, and `runthere_workers` lists only that one.

A token is permission to run commands on the worker, and an MCP client holds it for the agent, so an agent that can call `runthere_run` can run anything there as your user, and text it reads can try to steer it. Use the options above, the limits in the next section, and `--docker` on the worker. The server writes no messages to standard output except protocol replies, and its own notes go to standard error.

## Limiting what an agent can do

A token is permission to run commands on the worker. An agent can make mistakes, and text it reads can try to steer it, so treat its token accordingly.

- Run the worker with `--docker`, so jobs see only the project and the cache:

  ```bash
  runthere serve --docker python:3.12-slim
  ```

  Add `--docker-network none` if the jobs need no network.

- To see every command before it runs, start the worker with `--approve`. Each job then waits until you run `runthere worker approve` there ([Approving jobs](reference.md#approving-jobs)):

  ```bash
  runthere serve --approve --docker python:3.12-slim
  ```

- Issue a short-lived token with its own name, and revoke it when the task is done:

  ```bash
  runthere revoke <token-id>
  ```

- Jobs run one at a time unless you raise `--slots`.
- Cap what a job may use with the [limits on jobs](reference.md#limits-on-jobs), such as `--max-timeout`. With `--docker` they include memory and CPUs.
- On the worker, `runthere worker status` shows what the agent has running, `runthere worker pause` holds it off and `runthere worker log` shows what it ran.
- Each token sees only its own jobs and its own cache folder. Without `--docker` this is bookkeeping, not isolation: a job can read anything your user can.

See [the security model](security.md), and [Troubleshooting](troubleshooting.md) when something fails.
