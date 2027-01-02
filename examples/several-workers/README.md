# Run the same tests on two workers

Pair with more than one worker and choose which machine runs each job with `--host`.

```sh
sh examples/several-workers/run.sh
```

The script starts two throwaway workers (`alpha` and `beta`) on `127.0.0.1`, lists them with
`runthere hosts`, checks tool availability with `runthere check`, and runs the same small test suite
on each worker with `--host`.

## Sample output

```text
(worker 'alpha' started on 127.0.0.1 and paired)
(worker 'beta' started on 127.0.0.1 and paired)

$ runthere hosts
* alpha                   127.0.0.1:59605
  beta                    127.0.0.1:32963
[exit 0]

$ runthere check
* alpha  free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 0.04  memory 15.3 GB free of 15.7 GB  GPU none detected  runthere 0.1.7
    Finished jobs can be removed after 7 days.
  beta   free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 0.04  memory 15.3 GB free of 15.7 GB  GPU none detected  runthere 0.1.7
    Finished jobs can be removed after 7 days.
  here                                 Linux x86_64  4 CPUs, load 0.04  memory 15.3 GB free of 15.7 GB  GPU none detected  runthere 0.1.7
For the link speed, tools and upload size of one: runthere check --host NAME
[exit 0]

$ runthere run --host alpha --max-wait 60 -- python3 -m unittest -v
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job 7427d0004c96 on alpha (127.0.0.1): python3 -m unittest -v
runthere: Ctrl+C cancels the job; if only the connection drops it keeps running; pick the job up with: runthere wait 7427d0004c96 --host alpha --max-wait 60
test_math (test_check.SmokeTest.test_math) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
runthere: job 7427d0004c96 succeeded
[exit 0]

$ runthere run --host beta --max-wait 60 -- python3 -m unittest -v
runthere: uploaded project/: 1 of 1 files (1 KB sent)
runthere: job 8680f6981c9d on beta (127.0.0.1): python3 -m unittest -v
runthere: Ctrl+C cancels the job; if only the connection drops it keeps running; pick the job up with: runthere wait 8680f6981c9d --host beta --max-wait 60
test_math (test_check.SmokeTest.test_math) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
runthere: job 8680f6981c9d succeeded
[exit 0]
```
