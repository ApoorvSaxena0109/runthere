# Worker handover checklist

Use this checklist when lending a second machine to a coding agent for tests or builds.

## Before the first run

- Confirm the worker machine is on a trusted network.
- Check free disk space, memory, and required runtimes.
- Make sure the repository copy on the worker is clean.
- Decide which commands are allowed and which need approval.
- Keep secrets out of the shared workspace unless the job truly needs them.

## After the run

- Record the command, exit status, and run time.
- Save logs that explain a failure before cleaning the workspace.
- Confirm no local changes were left behind by mistake.
- Revoke temporary access when the machine is no longer needed.
