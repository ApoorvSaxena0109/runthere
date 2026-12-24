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

    def test_lines_added_in_another_encoding_are_read(self):
        """PowerShell's `>>` adds UTF-16 without a mark; `echo >>` of cmd adds bytes."""
        names = ("data/big.bin", "secret.txt", "caf\u00e9.csv", "keys.txt", "main.py")
        for name in names:
            self.write(name)
        added = "secret.txt\r\ncaf\u00e9.csv\r\n".encode("utf-16-le")
        for data in (b"data/\r\n" + added,
                     b"\xef\xbb\xbfdata/\n" + added,
                     b"data/" + added,  # no line break before it
                     b"data/\r\n" + added + "keys.txt\r\n".encode("utf-16-le"),
                     "data/\r\n".encode("utf-16") + added,
                     "secret.txt\r\ncaf\u00e9.csv\r\n".encode("utf-16") + b"data/\r\n"):
            with self.subTest(data=data):
                self.write(manifest.IGNORE_FILE, data)
                left = [name for name in self.sent() if name != "keys.txt"]
                self.assertEqual(left, ["main.py"])

    def test_utf_16_names_outside_latin_are_read(self):
        names = ("\u4e2d\u6587.txt", "\u0a85.txt", "main.py")
        for name in names:
            self.write(name)
        text = "\u4e2d\u6587.txt\r\n\u0a85.txt\r\n"  # the last one holds the byte of a line break
        self.write(manifest.IGNORE_FILE, text.encode("utf-16"))
        self.assertEqual(self.sent(), ["main.py"])

    def test_no_line_is_lost_to_a_wrong_guess_at_the_encoding(self):
        for name in ("secret.txt", "data/big.bin", "\u0d05\u0d0a.txt", "main.py"):
            self.write(name)
        plain = b"data/\r\nsecret.txt\r\n"
        mixed = "secret.txt\r\n\u0d05\u0d0a.txt\r\ndata/\r\n".encode("utf-16")
        for data in (plain + "\u4e00.txt\r\n".encode("utf-16-le"),
                     plain + "\u6700\u7ec8.xlsx\r\n".encode("utf-16-le"),
                     b"# note\0\nsecret.txt\ndata/\n", b"data/\nsecret.txt\n\0",
                     b"\0\x01\ndata/\nsecret.txt\n", plain + b"\0\0\0\0", mixed):
            with self.subTest(data=data):
                self.write(manifest.IGNORE_FILE, data)
                left = self.sent()
                self.assertNotIn("secret.txt", left)
                self.assertNotIn("data/big.bin", left)
        self.assertEqual(left, ["main.py"])  # of the last

    def test_added_names_that_hold_the_byte_of_a_line_break_or_of_zero_are_read(self):
        # Upload, up in the middle, Gujarati, one, a name in Chinese and one in Korean.
        names = ("\u4e0a\u4f20.txt", "\u4e2d\u4e0a.txt", "\u0a85\u0a85.txt", "\u4e00.txt",
                 "\u6700\u7ec8.xlsx", "\uac00.txt")
        for name in (*names, "secret.txt", "data/big.bin", "main.py"):
            self.write(name)
        added = "".join(f"{name}\r\n" for name in (*names, "secret.txt")).encode("utf-16-le")
        for before in (b"data/\r\n", b"data/\n", b"\xef\xbb\xbfdata/\r\n",
                       b"data/\r\n" + "other\r\n".encode("utf-16-le")):
            with self.subTest(before=before):
                self.write(manifest.IGNORE_FILE, before + added)
                self.assertEqual(self.sent(), ["main.py"])
        for name in names:  # each as the first one added, and alone
            with self.subTest(name=name):
                self.write(manifest.IGNORE_FILE,
                           b"data/\r\nsecret.txt\r\n" + f"{name}\r\n".encode("utf-16-le"))
                self.assertEqual(self.sent(), sorted(set(names) - {name} | {"main.py"}))

    def test_a_character_is_not_taken_for_a_pattern_with_a_wildcard(self):
        for name in ("config.json", "\u4e2a.txt", "run.log", "secret.txt", "PLAN", "main.py"):
            self.write(name)
        # The character is the bytes of `*N`, which would leave out all that ends in n.
        self.write(manifest.IGNORE_FILE,
                   b"data/\r\n" + "\u4e2a.txt\r\n".encode("utf-16-le"))
        self.assertEqual(self.sent(), ["PLAN", "config.json", "main.py", "run.log", "secret.txt"])
        # A pattern with a wildcard on a last line that has no line break still counts.
        self.write(manifest.IGNORE_FILE, b"*.log" + "secret.txt\r\n".encode("utf-16-le"))
        self.assertEqual(self.sent(), ["PLAN", "config.json", "main.py", "\u4e2a.txt"])

    def test_a_last_line_beyond_ascii_and_without_a_line_break_is_kept_apart(self):
        for name in ("caf\u00e9.csv", "secret.txt", "main.py"):
            self.write(name)
        self.write(manifest.IGNORE_FILE,
                   "caf\u00e9.csv".encode("utf-8") + "secret.txt\r\n".encode("utf-16-le"))
        self.assertEqual(self.sent(), ["main.py"])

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


class SpellingTests(Project):
    def setUp(self):
        super().setUp()
        for name in ("data/1", "out/cache/1", "main.py", "src/main.py"):
            self.write(name)

    def test_a_leading_dot_slash_means_the_top_folder(self):
        self.write(manifest.IGNORE_FILE, b"./data\n./main.py\n")
        self.assertEqual(self.sent(), ["out/cache/1", "src/main.py"])

    def test_backslashes_separate_folders_on_windows(self):
        # What Windows does, wherever this runs.
        with mock.patch.object(portable, "WINDOWS", True):
            for spelling in ("data\\", ".\\data", "\\data", "data"):
                self.write(manifest.IGNORE_FILE, spelling.encode() + b"\nout\\cache\\\n")
                self.assertEqual(self.sent(), ["main.py", "src/main.py"], spelling)
            self.write(manifest.IGNORE_FILE, b".\\main.py\r\n")
            self.assertEqual(self.sent(), ["data/1", "out/cache/1", "src/main.py"])


class CapitalsTests(Project):
    NAMES = (".ENV", ".Env.local", "server.KEY", "cert.PEM", "ID_RSA", ".SSH/config",
             ".Aws/credentials", ".NETRC", "kept.txt")

    def setUp(self):
        super().setUp()
        for name in self.NAMES:
            self.write(name)

    @unittest.skipIf(os.name == "nt", "Windows ignores case in every pattern")
    def test_secrets_are_left_out_whatever_their_capitals_on_a_mac(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(self.sent(), ["kept.txt"])

    @unittest.skipIf(os.name == "nt", "Windows ignores case in every pattern")
    def test_the_users_own_patterns_and_other_systems_keep_case(self):
        self.write(manifest.IGNORE_FILE, b"KEPT.txt\n")
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(self.sent(), ["kept.txt"])
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(len(self.sent()), len(self.NAMES))


if __name__ == "__main__":
    unittest.main()
