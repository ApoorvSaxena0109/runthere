import os
import sys

# `python -m` puts the current folder first in the search for modules. That is often a project,
# and its `json.py` or `secrets.py` must not be taken for Python's own.
try:
    if sys.path[:1] == [os.getcwd()]:
        del sys.path[0]
except OSError:  # the folder is gone, and no module can come from it
    pass

from .cli import main  # noqa: E402

sys.exit(main())
