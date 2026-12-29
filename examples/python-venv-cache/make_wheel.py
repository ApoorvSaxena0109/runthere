"""Build the example's tiny pure-Python wheel using only the standard library."""

import base64
import csv
import hashlib
import io
import sys
import zipfile
from pathlib import Path

DIST_INFO = "runthere_example-1.0.dist-info"
FILES = {
    "runthere_example.py": b"answer = 42\n",
    f"{DIST_INFO}/METADATA": b"Metadata-Version: 2.1\nName: runthere-example\nVersion: 1.0\n",
    f"{DIST_INFO}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
}


def main(directory: Path) -> None:
    destination = directory / "runthere_example-1.0-py3-none-any.whl"
    record = io.StringIO()
    rows = csv.writer(record, lineterminator="\n")
    with zipfile.ZipFile(destination, "w") as wheel:
        for name, contents in FILES.items():
            wheel.writestr(name, contents)
            digest = base64.urlsafe_b64encode(hashlib.sha256(contents).digest()).rstrip(b"=").decode()
            rows.writerow((name, f"sha256={digest}", len(contents)))
        record_path = f"{DIST_INFO}/RECORD"
        rows.writerow((record_path, "", ""))
        wheel.writestr(record_path, record.getvalue())


if __name__ == "__main__":
    main(Path(sys.argv[1]))
