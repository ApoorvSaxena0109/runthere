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
* alpha                   127.0.0.1:51511
  beta                    127.0.0.1:53125
[exit 0]

$ runthere check
* alpha  free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 0.23  memory 14.7 GB free of 15.6 GB  GPU none detected  runthere 0.1.2
  beta   free (0 running, 0 queued)    Linux x86_64  4 CPUs, load 0.23  memory 14.7 GB free of 15.6 GB  GPU none detected  runthere 0.1.2
  here                                 Linux x86_64  4 CPUs, load 0.23  memory 14.7 GB free of 15.6 GB  GPU none detected  runthere 0.1.2
For the link speed, tools and upload size of one: runthere check --host NAME
[exit 0]

$ runthere run --host alpha --max-wait 60 -- python3 -m unittest -v
test_math (test_check.SmokeTest.test_math) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
[exit 0]

$ runthere run --host beta --max-wait 60 -- python3 -m unittest -v
test_math (test_check.SmokeTest.test_math) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
[exit 0]
```
