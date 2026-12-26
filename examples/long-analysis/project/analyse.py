"""Summarize the example measurements into a result folder."""

import csv
import json
import os
import shutil
import time
from pathlib import Path


cache = Path(os.environ["RUNTHERE_CACHE"]) / "long-analysis"
cache.mkdir(parents=True, exist_ok=True)
cached_data = cache / "measurements.csv"
source_data = Path("data") / "measurements.csv"
if source_data.is_file():
    shutil.copy2(source_data, cached_data)
elif not cached_data.is_file():
    raise FileNotFoundError("data/measurements.csv is missing and is not in RUNTHERE_CACHE")

with cached_data.open(encoding="utf-8", newline="") as data_file:
    rows = list(csv.DictReader(data_file))
values = [float(row["value"]) for row in rows]
time.sleep(1)  # stand in for an analysis that takes longer than a terminal command
results = Path("results")
results.mkdir(exist_ok=True)
(results / "summary.json").write_text(
    json.dumps({"rows": len(values), "mean": sum(values) / len(values)}, indent=2) + "\n",
    encoding="utf-8",
)
