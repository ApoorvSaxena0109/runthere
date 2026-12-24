"""What `.runthereignore` and the built-in rules leave out of an upload."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import manifest, portable


class Project(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def write(self, name, data=b"x"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def sent(self) -> list:
        return sorted(entry[0] for entry in manifest.scan(self.root)[0]
                      if entry[0] != manifest.IGNORE_FILE)


class EncodingTests(Project):
    def test_an_ignore_file_in_utf_16_is_read(self):
        for name in ("customers.csv", "data/big.bin", "main.py"):
            self.write(name)
        text = "customers.csv\r\ndata/\r\n"
        for data in (text.encode("utf-16"), b"\xfe\xff" + text.encode("utf-16-be"),
                     b"\xff\xfe" + text.encode("utf-16-le")):
            self.write(manifest.IGNORE_FILE, data)
            self.assertEqual(self.sent(), ["main.py"], data[:2])

    def test_a_cut_off_utf_16_file_is_still_read(self):
        for name in ("customers.csv", "main.py"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, "customers.csv\n".encode("utf-16") + b"x")
        self.assertEqual(self.sent(), ["main.py"])


class FolderPatternTests(Project):
    def test_a_final_slash_leaves_out_folders_only(self):
        for name in ("data/big.bin", "src/data", "scripts/data", "out/cache/x", "lib/cache"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, b"data/\ncache/\n")
        self.assertEqual(self.sent(), ["lib/cache", "scripts/data", "src/data"])

    def test_it_also_holds_for_patterns_from_the_top_and_in_any_folder(self):
        for name in ("data", "a/logs", "b/logs/1", "build/1", "a/build"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, b"/data/\n**/logs/\n/build/\n")
        self.assertEqual(self.sent(), ["a/build", "a/logs", "data"])

    def test_without_the_slash_files_and_folders_are_left_out(self):
        for name in ("data/big.bin", "src/data", "main.py"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, b"data\n")
        self.assertEqual(self.sent(), ["main.py"])


