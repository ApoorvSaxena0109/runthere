# Keep the analysis input on the worker

**For:** a CSV analysis that runs on another machine, may take a while, and writes a result folder
that you want back on the client.

## On your machines

Once, start the worker with `runthere serve` on Linux or macOS. On the client, pair with the worker
using `runthere pair --ip <its address>`. Keep the worker running until the job finishes.

The sample project has `data/measurements.csv` and `analyse.py`. Run it from the project folder:

```sh
runthere run --workspace --detach -o results/ -- python3 analyse.py
runthere wait <job-id> -o results/
```

The first command prints a job ID and returns while the worker continues. `wait` uses the same
project and brings back `results/summary.json` when it is ready.

For repeated analyses, use `--workspace` from the first run to keep the project. The sample copies
the input into `$RUNTHERE_CACHE/long-analysis/` on the worker, which persists between jobs. After
the first upload and run, add `data/` to `.runthereignore`; the CSV then stays in the worker cache
and is not sent again. Do not add that ignore rule before the first run unless you have already put
the CSV in the worker cache.

```sh
printf 'data/\n' > .runthereignore
runthere run --workspace --detach -o results/ -- python3 analyse.py
runthere wait <job-id> -o results/
```

## Run it on one computer

```sh
./run.sh
RUNTHERE_SRC=/path/to/checkout/src ./run.sh
```

The script starts a throwaway worker on 127.0.0.1, pairs with it, and removes its temporary files
on exit. It runs the analysis twice: the second run leaves out the input folder and reuses the
worker cache. No installed runthere settings are touched.
