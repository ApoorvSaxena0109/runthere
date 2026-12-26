import os
import unittest
from pathlib import Path
from unittest.mock import patch

from runthere.store import home


class WorkerHomeTests(unittest.TestCase):
    def test_relative_home_keeps_cache_absolute(self):
        with patch.dict(os.environ, RUNTHERE_HOME="state"):
            self.assertEqual(home() / "server" / "cache", Path.cwd() / "state" / "server" / "cache")
        with patch.dict(os.environ, RUNTHERE_HOME=str(Path.cwd())):
            self.assertEqual(home(), Path.cwd())
