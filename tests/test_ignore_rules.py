"""What `.runthereignore` and the built-in rules leave out of an upload."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, check, cli, manifest, portable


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

    def test_utf_16_names_outside_latin_are_read(self):
        names = ("\u4e2d\u6587.txt", "\u0a85.txt", "main.py")
        for name in names:
            self.write(name)
        text = "\u4e2d\u6587.txt\r\n\u0a85.txt\r\n"  # the last one holds the byte of a line break
        self.write(manifest.IGNORE_FILE, text.encode("utf-16"))
        self.assertEqual(self.sent(), ["main.py"])

    def test_a_file_that_mixes_encodings_stops_the_upload(self):
        """Guessing where one ends would upload a file that was meant to stay."""
        self.write("secret.txt")
        added = "secret.txt\r\n".encode("utf-16-le")
        chinese = "\u672a\u5f00\u7968.csv\r\n".encode("utf-16-le")  # holds the bytes of `*`
        wide = "data/\r\n".encode("utf-16")
        for data in (b"data/\r\n" + added,  # PowerShell's >> on a UTF-8 file
                     b"\xef\xbb\xbfdata/\n" + added,
                     b"data/" + added,
                     b"a\r\n" + chinese,
                     b"data/" + "\u4e0a\u4f20.txt\r\n".encode("utf-16-le"),
                     "secret.txt\r\n".encode("utf-16-le"),  # UTF-16 with no mark
                     b"data/\n\0",
                     wide + b"a\r\n",  # echo of the Command Prompt on a UTF-16 file
                     wide + b"ab\r\n",
                     wide + b"abc\r\nabc\r\n",
                     wide + b"ab\n",  # echo of a shell
                     wide + b"abc\n"):
            with self.subTest(data=data):
                self.write(manifest.IGNORE_FILE, data)
                with self.assertRaisesRegex(RunthereError, "mixes two encodings"):
                    self.sent()


class NotUtf8Tests(Project):
    """A pattern saved in an ANSI code page."""

    def setUp(self):
        super().setUp()
        self.write("main.py")
        self.write(manifest.IGNORE_FILE, b"# caf\xe9\n\nmain.txt\ndonn\xe9es.csv\n\xe9t\xe9/\n")

    def test_windows_and_macos_stop_and_name_the_line(self):
        for windows, platform in ((True, "win32"), (False, "darwin")):
            with mock.patch.object(portable, "WINDOWS", windows), \
                    mock.patch.object(sys, "platform", platform), \
                    self.assertRaisesRegex(RunthereError, "line 4 is not valid UTF-8"):
                manifest.load_ignores(self.root)

    def test_linux_keeps_the_bytes_and_says_so_once(self):
        notes: list = []
        with mock.patch.object(portable, "WINDOWS", False), \
                mock.patch.object(sys, "platform", "linux"):
            patterns = manifest.load_ignores(self.root, notes.append)
        self.assertTrue(manifest.ignored(b"donn\xe9es.csv".decode("utf-8", "surrogateescape"), patterns))
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("line 4 is not valid UTF-8", notes[0])

    def test_a_comment_in_another_encoding_stops_nothing(self):
        self.write(manifest.IGNORE_FILE, b"# caf\xe9\nnothing\n")
        with mock.patch.object(portable, "WINDOWS", True):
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


class MiddleStarsTests(Project):
    def test_two_stars_between_names_also_stand_for_no_folder(self):
        for name in ("logs/x.log", "logs/sub/y.log", "cfg/secret.json", "a/b/c", "a/x/b/y/c",
                     "keep.py"):
            self.write(name)
        for lead in ("", "/", "./"):
            lines = [f"{lead}logs/**/*.log", f"{lead}cfg/**/secret.json", f"{lead}a/**/b/**/c"]
            self.write(manifest.IGNORE_FILE, "\n".join(lines).encode())
            self.assertEqual(self.sent(), ["keep.py"], lead)

    def test_after_a_first_two_stars_and_for_folders(self):
        for name in ("p/a/b", "q/r/a/b", "d/e/f", "keep.py"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, b"**/a/**/b\nd/**/e/\n")
        self.assertEqual(self.sent(), ["keep.py"])

    def test_a_final_two_stars_and_a_slash_keep_the_folder_itself(self):
        for name in ("a/top", "a/sub/deep"):
            self.write(name)
        self.write(manifest.IGNORE_FILE, b"a/**/\n")
        self.assertEqual(self.sent(), ["a/top"])
        self.assertFalse(manifest.ignored("a", ["a/**/"]))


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


class PrivateKeyTests(Project):
    def test_additional_private_key_files_are_not_uploaded(self):
        for name in ("id_dsa", "id_dsa_work", "id_ecdsa", "id_ecdsa_work", "bundle.p12",
                     "bundle.pfx", "deploy.ppk", "ordinary.txt"):
            self.write(name)
        self.assertEqual(self.sent(), ["ordinary.txt"])


class CapitalsTests(Project):
    NAMES = (".ENV", ".Env.local", "server.KEY", "cert.PEM", "ID_RSA", ".SSH/config",
             ".Aws/credentials", ".NETRC", "kept.txt")

    def setUp(self):
        super().setUp()
        for name in self.NAMES:
            self.write(name)

    @unittest.skipIf(os.name == "nt", "Windows ignores case in every pattern")
    def test_secrets_are_left_out_whatever_their_capitals(self):
        for system in ("darwin", "linux"):
            with self.subTest(system=system), mock.patch.object(sys, "platform", system):
                self.assertEqual(self.sent(), ["kept.txt"])

    @unittest.skipIf(os.name == "nt", "Windows ignores case in every pattern")
    def test_the_users_own_patterns_keep_case(self):
        self.write(manifest.IGNORE_FILE, b"KEPT.txt\n")
        for system in ("darwin", "linux"):
            with self.subTest(system=system), mock.patch.object(sys, "platform", system):
                self.assertEqual(self.sent(), ["kept.txt"])


class HomeInsideTests(Project):
    """A folder that holds the home directory."""

    def setUp(self):
        super().setUp()
        self.home(self.root / "users" / "me")
        self.write("users/me/notes.txt")
        self.write("main.py")

    def home(self, path):
        patch = mock.patch.dict(os.environ, {"HOME": str(path), "USERPROFILE": str(path)})
        patch.start()
        self.addCleanup(patch.stop)

    def run_from(self, folder) -> str:
        """What `run` says; `reached` if it went on to the worker."""
        err = io.StringIO()
        with mock.patch.object(cli, "resolve_token"), \
                mock.patch.object(cli, "connect", side_effect=RunthereError("reached")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["run", "--dir", str(folder), "--", "true"]), 125)
        return err.getvalue()

    def test_run_refuses_it_and_says_how_to_leave_the_home_out(self):
        for folder in (self.root, self.root / "users"):
            said = self.run_from(folder)
            line = "/users/me/" if folder == self.root else "/me/"
            self.assertIn("your home directory is inside it", said)
            self.assertIn(f"line {line} in ", said)
            self.assertNotIn("reached", said)

    def test_run_goes_on_once_the_ignore_rules_leave_it_out(self):
        for pattern in (b"/users/me/\n", b"users/\n", b"users\n"):
            self.write(manifest.IGNORE_FILE, pattern)
            self.assertIn("reached", self.run_from(self.root), pattern)
            self.assertEqual(self.sent(), ["main.py"], pattern)

    def test_a_home_elsewhere_or_missing_changes_nothing(self):
        for path in (self.root / "nobody", Path(self.root.anchor), self.root.parent / "other"):
            self.home(path)
            self.assertIn("reached", self.run_from(self.root), path)

    def test_check_does_not_look_at_it(self):
        self.assertIsNone(check._project(None, self.root, 1 << 20))


if __name__ == "__main__":
    unittest.main()
