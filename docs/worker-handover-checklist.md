# Worker handover checklist

Use this when someone else will run jobs on your worker.

- Run `runthere check` first, so they can see what the worker has before sending a job.
- List secrets and private files in `.runthereignore`, so they stay on your machine and are not uploaded.
- When they are done, run `runthere worker clean` on the worker to clear finished output and downloads.
- Take access back with `runthere revoke <token-id>`. Run `runthere tokens` to find the token ID.
