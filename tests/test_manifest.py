import errno
import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, manifest


def temporary_directory(case: unittest.TestCase) -> Path:
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def entry(path: str, data: bytes = b"x", size=None, mode=0o644, mtime_ns=1, digest=None) -> list:
    return [path, len(data) if size is None else size, mode, mtime_ns, digest or sha(data)]


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        self.project = self.root / "project"
        self.project.mkdir()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, name: str, data: bytes = b"x", age: float = 60) -> Path:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        then = time.time() - age
        os.utime(path, (then, then))
        return path

    def paths(self, cache=None) -> list:
        return [file[0] for file in manifest.scan(self.project, cache)[0]]

    def test_other_version_control_directories_and_conda_environments(self):
        self.write(".hg/store/data")
        self.write("src/.svn/entries")
        self.write("tools/env/conda-meta/history")
        self.write("tools/env/bin/python")
        self.write("plain/conda-meta")  # A file with this name is not an environment.
        self.write("plain/source.py")
        left_out = []
        files = manifest.scan(self.project, left_out=left_out)[0]
        self.assertEqual(sorted(entry[0] for entry in files), ["plain/conda-meta", "plain/source.py"])
        self.assertCountEqual(left_out, [".hg/", "src/.svn/", "tools/env/"])

    def test_a_virtual_environment_of_any_name_is_left_out(self):
        self.write("env/pyvenv.cfg")
        self.write("env/lib/big.py")
        self.write("src/env/kept.py")
        left_out = []
        files = manifest.scan(self.project, left_out=left_out)[0]
        self.assertEqual([entry[0] for entry in files], ["src/env/kept.py"])
        self.assertEqual(left_out, ["env/"])

    def test_secrets_caches_and_links_are_left_out(self):
        for name in ("main.py", ".env", "server.pem", "data.csv", "x.runthere-part",
                     ".pytest_cache/a", ".mypy_cache/b", ".ruff_cache/c", ".git/config"):
            self.write(name)
        self.write(".runthereignore", b"data.csv\n")
        (self.project / "link").symlink_to("/etc/hostname")
        (self.project / "folder-link").symlink_to("/etc")
        os.mkfifo(self.project / "pipe")
        files, dirs, skipped = manifest.scan(self.project)
        self.assertEqual([file[0] for file in files], [".runthereignore", "main.py"])
        self.assertEqual(dirs, [])
        self.assertEqual(sorted(skipped), ["folder-link", "link", "pipe"])

    def test_entries_record_content_mode_time_and_empty_folders(self):
        script = self.write("bin/run.sh", b"#!/bin/sh\n")
        script.chmod(0o4775)
        self.write("nothing", b"")
        (self.project / "empty" / "inner").mkdir(parents=True)
        files, dirs, _ = manifest.scan(self.project)
        by_path = {file[0]: file[1:] for file in files}
        self.assertEqual(by_path["bin/run.sh"],
                         [10, 0o755, script.stat().st_mtime_ns, sha(b"#!/bin/sh\n")])
        self.assertEqual(by_path["nothing"][::3], [0, manifest.EMPTY])
        self.assertEqual(sorted(dirs), ["empty", "empty/inner"])
        manifest.validate(files, dirs)

    def test_a_name_that_is_not_utf8_is_named(self):
        try:
            with open(os.path.join(os.fsencode(self.project), b"bad\xff"), "wb"):
                pass
        except OSError as exc:
            if exc.errno != errno.EILSEQ:
                raise
            self.skipTest("this disk refuses names that are not UTF-8")
        with self.assertRaisesRegex(RunthereError, r"not valid UTF-8.*bad\ufffd.*Rename it.*\.runthereignore"):
            manifest.scan(self.project)

    @unittest.skipIf(os.geteuid() == 0, "root can read anything")
    def test_a_folder_that_cannot_be_listed_is_an_error(self):
        self.write("private/data")
        folder = self.project / "private"
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        with self.assertRaisesRegex(PermissionError, "private"):
            manifest.scan(self.project)

    def test_an_ignore_file_may_hold_any_bytes_and_start_with_a_mark(self):
        for name in ("main.py", "data.csv", "notes.log"):
            self.write(name)
        self.write(".runthereignore", b"\xef\xbb\xbfdata.csv\n# caf\xe9\n*.log\n")
        self.assertEqual(self.paths(), [".runthereignore", "main.py"])

    @unittest.skipIf(sys.platform == "darwin", "build/ and Build/ are one folder on this disk")
    def test_user_ignore_patterns_follow_platform_case_sensitivity(self):
        self.write("build/out.bin")
        self.write("Build/out.bin")
        self.write(".runthereignore", b"build/\n")
        expected = [".runthereignore"] if os.name == "nt" else [
            ".runthereignore", "Build/out.bin"
        ]
        self.assertEqual(self.paths(), expected)

    def test_unchanged_files_are_not_read_again(self):
        self.write("a", b"one")
        cache = manifest.StatCache(self.project)
        first = manifest.scan(self.project, cache)[0]
        cache.save()
        again = manifest.StatCache(self.project)
        with mock.patch.object(manifest, "hash_file", side_effect=AssertionError("read again")):
            self.assertEqual(manifest.scan(self.project, again)[0], first)

    def test_a_rewrite_that_restores_the_time_is_noticed(self):
        path = self.write("a", b"one")
        before = path.stat()
        cache = manifest.StatCache(self.project)
        manifest.scan(self.project, cache)
        time.sleep(0.05)
        path.write_bytes(b"two")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(manifest.scan(self.project, cache)[0][0][4], sha(b"two"))

    def test_fresh_and_future_files_are_not_cached(self):
        self.write("fresh", age=0)
        self.write("future", age=-3600)
        self.write("old")
        cache = manifest.StatCache(self.project)
        manifest.scan(self.project, cache)
        self.assertEqual(list(cache.entries), ["old"])

    def test_a_damaged_or_unwritable_cache_is_ignored(self):
        self.write("a", b"one")
        cache = manifest.StatCache(self.project)
        cache.path.parent.mkdir(parents=True)
        for damage in (b"{not json", b"[1, 2]", b'{"a": 5}', b'{"a": [1]}', b"\xff\xfe",
                       b"[" * 100000):
            cache.path.write_bytes(damage)
            damaged = manifest.StatCache(self.project)
            self.assertEqual(manifest.scan(self.project, damaged)[0][0][4], sha(b"one"), damage)
        # A file where the cache folder should be makes every write fail.
        os.environ["RUNTHERE_HOME"] = str(self.project / "a")
        unwritable = manifest.StatCache(self.project)
        manifest.scan(self.project, unwritable)
        unwritable.save()

    def test_old_cache_files_are_pruned_but_recent_cache_is_kept(self):
        cache = manifest.StatCache(self.project)
        cache.path.parent.mkdir(parents=True)
        old = cache.path.parent / ("a" * 32 + ".json")
        recent = cache.path.parent / ("b" * 32 + ".json")
        old.write_text("{}")
        recent.write_text("{}")
        stale_time = time.time() - manifest.CACHE_SECONDS - 1
        os.utime(old, (stale_time, stale_time))

        self.assertTrue(cache.save())

        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())


class ValidateTests(unittest.TestCase):
    def test_hostile_manifests_are_rejected(self):
        bad_paths = ["", "/etc/passwd", "../up", "a/../../up", "a//b", "a/./b", "a/", ".",
                     "nul\0byte", "\ud800", "n" * 256, "/".join("d" * 70), "a/" * 3000 + "b", 7]
        bad = [([entry(path)], []) for path in bad_paths]
        bad += [([], [path]) for path in bad_paths]
        bad += [
            ([entry("a"), entry("a")], []),
            ([entry("a")], ["a"]),
            ([entry("a"), entry("a/b")], []),
            ([entry("a/b")], ["a/b/c"]),
            ([entry("a", size=-1)], []),
            ([entry("a", size=True)], []),
            ([entry("a", size=1.0)], []),
            ([entry("a", size=2**64)], []),
            ([entry("a", mtime_ns=-1)], []),
            ([entry("a", mtime_ns=2**70)], []),
            ([entry("a", mode="rw")], []),
            ([entry("a", digest="0" * 63)], []),
            ([entry("a", digest="G" * 64)], []),
            ([entry("a", digest="0" * 64 + "\n")], []),
            ([entry("a", size=0)], []),
            ([entry("a", b"", size=3)], []),
            ([entry("a"), entry("b", size=9)], []),
            ([["a", 1]], []),
            (["abcde"], []),
            ({"a": 1}, []),
            ([], "abc"),
        ]
        for files, dirs in bad:
            with self.assertRaises(RunthereError, msg=repr((files, dirs))[:120]):
                manifest.validate(files, dirs)

    def test_too_many_entries_or_folders(self):
        with mock.patch.object(manifest, "MAX_ENTRIES", 3):
            manifest.validate([entry("a"), entry("b")], ["c"])
            with self.assertRaisesRegex(RunthereError, "too many"):
                manifest.validate([entry("a"), entry("b")], ["c", "d"])
            with self.assertRaisesRegex(RunthereError, "too many"):
                manifest.validate([entry("a/b/c/d/e")], [])

    def test_case_insensitive_workers_reject_names_that_would_merge(self):
        clashes = [
            ([entry("Readme"), entry("README")], []),
            ([entry("é"), entry("é")], []),
            ([entry("A/x"), entry("a/y")], []),
            ([entry("Data")], ["data/sub"]),
        ]
        for files, dirs in clashes:
            manifest.validate(files, dirs)
            with self.assertRaises(RunthereError):
                manifest.validate(files, dirs, fold=True)


class SafeOpenTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        self.work = self.root / "work"
        (self.work / "sub").mkdir(parents=True)
        (self.work / "sub" / "file").write_text("fine")
        (self.root / "secret").write_text("key")

    def refused(self, path: str) -> None:
        with self.assertRaises((RunthereError, OSError), msg=path):
            manifest.open_beneath(self.work, path)

    def test_a_plain_file_opens(self):
        with os.fdopen(manifest.open_beneath(self.work, "sub/file")[0], "rb") as handle:
            self.assertEqual(handle.read(), b"fine")

    def test_links_and_special_files_are_refused(self):
        (self.work / "out").symlink_to(self.root / "secret")
        (self.work / "up").symlink_to(self.root)
        (self.work / "inside").symlink_to("sub")
        os.mkfifo(self.work / "pipe")
        for path in ("out", "up/secret", "inside/file", "pipe", "sub", "../secret"):
            self.refused(path)

    def test_the_root_itself_may_not_be_a_link(self):
        (self.root / "moved").symlink_to(self.work)
        with self.assertRaises((RunthereError, OSError)):
            manifest.open_beneath(self.root / "moved", "sub/file")


class AnchoredIgnoreTests(unittest.TestCase):
    def scan(self, patterns: str) -> list:
        root = temporary_directory(self)
        for name in ("secret.txt", "sub/secret.txt", "data/big.csv", "sub/data/big.csv",
                     "a/b/notes.md", "notes.md", "out/x.log", "keep.py"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        (root / ".runthereignore").write_text(patterns)
        return sorted(e[0] for e in manifest.scan(root)[0] if e[0] != ".runthereignore")

    def test_a_leading_slash_means_the_top_of_the_project(self):
        self.assertEqual(self.scan("/secret.txt\n/data/\n/*.md\n"),
                         ["a/b/notes.md", "keep.py", "out/x.log", "sub/data/big.csv",
                          "sub/secret.txt"])

    def test_two_stars_and_a_slash_mean_any_folder(self):
        self.assertEqual(self.scan("**/secret.txt\n**/data/big.csv\n**/b/notes.md\n"),
                         ["keep.py", "notes.md", "out/x.log"])

    def test_patterns_matched_together_each_still_count(self):
        patterns = ["a*b*c", "d*e*f", "[gh].log", "src/*.tmp", "**/out/*", "/top"]
        for path in ("aXbYc", "deep/dXeYf", "h.log", "src/x/y.tmp", "out/x", "a/out/x", "top"):
            self.assertTrue(manifest.ignored(path, patterns), path)
        for path in ("aXc", "i.log", "lib/x.tmp", "outx", "a/top"):
            self.assertFalse(manifest.ignored(path, patterns), path)
        self.assertFalse(manifest.ignored("anything", []))


if __name__ == "__main__":
    unittest.main()
