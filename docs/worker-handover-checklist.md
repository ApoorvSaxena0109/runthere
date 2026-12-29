# Worker handover checklist

Use this when someone else will run jobs on your worker.

Before:

- Decide how far you trust them. Without `--docker`, a job can read, change and delete anything your user can, so pair only people you would let log in as you. See [the security model](security.md).
- Run `runthere code` on the worker and give them the pairing code.
- Ask them to run `runthere check` after pairing, to see what the worker has, and to list their secrets in `.runthereignore`, so those are not uploaded to you.

After:

- Run `runthere tokens` on the worker to find their token ID, then `runthere revoke <token-id> --same-client`, which also revokes the tokens of any earlier pairing of their computer. That refuses new requests and cancels their jobs. It does not undo what jobs already changed.
- Run `runthere worker clean` to delete finished jobs with their results, caches, workspaces and uploaded files. It deletes these for every token, yours too, so download results you need first.
