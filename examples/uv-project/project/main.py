import os
import sys

print("python:", sys.version.split()[0])
print("venv:", os.environ.get("VIRTUAL_ENV", ""))
print("result:", sum(range(1, 11)))
