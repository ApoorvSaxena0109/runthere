"""The client on Windows: names, locks, and every client command against a worker.

Runs on Linux, macOS and Windows. The worker is not supported on Windows; the
end-to-end tests here run one there anyway, with its process handling replaced, so
that the real `runthere` command has something to talk to.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shlex
import re
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import runthere
from runthere import (RunthereError, agent, blobs, cli, download, jobs, limits, manifest, portable,
                      processes, report, results, store, system)
from runthere import report as report_module
from runthere.server import WorkerServer

ON_WINDOWS = os.name == "nt"
PACKAGE_PARENT = str(Path(runthere.__file__).resolve().parents[1])


def temporary_directory(case: unittest.TestCase) -> Path:
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


def as_windows(case: unittest.TestCase) -> None:
    """Apply the Windows rules for names and quoting, whatever this computer is."""
    patch = mock.patch.object(portable, "WINDOWS", True)
    patch.start()
    case.addCleanup(patch.stop)


def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EnvironmentFileTests(unittest.TestCase):
    def test_env_file_reads_values_copies_shell_variables_and_skips_comments(self):
        path = temporary_directory(self) / "local.env"
        path.write_text("# local settings\n\nBATCH=32\nURL=https://host/a=b\nFROM_SHELL\n",
                        encoding="utf-8")
        with mock.patch.dict(os.environ, {"FROM_SHELL": "copied"}):
            self.assertEqual(cli.parse_env_file(str(path)), {
                "BATCH": "32", "URL": "https://host/a=b", "FROM_SHELL": "copied"})

    def test_explicit_env_values_override_env_file_values(self):
        path = temporary_directory(self) / "local.env"
        path.write_text("BATCH=from-file\nFILE_ONLY=yes\n", encoding="utf-8")
        self.assertEqual(cli.run_environment(str(path), ["BATCH=from-cli", "CLI_ONLY=yes"]), {
            "BATCH": "from-cli", "FILE_ONLY": "yes", "CLI_ONLY": "yes"})

    def test_malformed_env_file_reports_line_without_echoing_value(self):
        path = temporary_directory(self) / "local.env"
        path.write_text("OK=yes\nBAD KEY=private-canary\n", encoding="utf-8")
        with self.assertRaises(RunthereError) as raised:
            cli.parse_env_file(str(path))
        self.assertIn("line 2", str(raised.exception))
        self.assertNotIn("private-canary", str(raised.exception))

    def test_missing_env_file_shell_variable_names_its_line(self):
        path = temporary_directory(self) / "local.env"
        path.write_text("# comment\nghp_private-canary\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RunthereError, "line 2") as raised:
                cli.parse_env_file(str(path))
        self.assertNotIn("ghp_private-canary", str(raised.exception))


class FakeWorker:
    """Answers the two requests of a download from a dictionary of files."""

    def __init__(self, files: dict):
        self.contents = files
        self.cut_after = None  # end the next stream after this many bytes
        self.offsets: list = []

    def files(self, job_id: str, request: dict) -> dict:
        entries = [{"path": path, "size": len(data), "mode": 0o644, "sha256": digest_of(data),
                    "status": "added", "before": None} for path, data in self.contents.items()]
        return {"files": entries, "deleted": [], "unmatched": []}

    def fetch(self, job_id: str, entries: list):
        stream = b""
        for path, offset in entries:
            data = self.contents[path]
            self.offsets.append(offset)
            stream += blobs.header(digest_of(data), len(data) - offset, offset) + data[offset:]
        if self.cut_after is not None:
            stream, self.cut_after = stream[:self.cut_after], None
        return mock.Mock(), io.BytesIO(stream)

    def retrying(self):
        pass


JOB = "0123456789ab"


class NameRuleTests(unittest.TestCase):
    def setUp(self):
        as_windows(self)

    def test_find_explains_a_different_certificate_at_a_saved_address(self):
        config = {"hosts": {"box": {"token": "unused",
                                     "addresses": [["192.168.1.8", 7722]]}},
                  "default": "box"}
        args = mock.Mock()
        args.name, args.network, args.port = "box", [], None
        with mock.patch.object(cli, "load_hosts", return_value=config), \
                mock.patch.object(cli.security, "decode_token",
                                  return_value={"fingerprint": "expected"}), \
                mock.patch.object(cli.reach, "saved", return_value=[("192.168.1.8", 7722)]), \
                mock.patch.object(cli.reach, "probe", return_value="other"), \
                mock.patch.object(cli.reach, "nearby", return_value=["192.168.1.0/24"]), \
                mock.patch.object(cli.system, "local_addresses", return_value=[]), \
                mock.patch.object(cli.reach, "search", return_value=None), \
                mock.patch.object(cli, "say"), self.assertRaises(RunthereError) as error:
            cli.cmd_find(args)
        self.assertEqual(error.exception.kind, "certificate")
        self.assertIn("a different certificate answers at saved address 192.168.1.8:7722",
                      str(error.exception))
        self.assertIn("If 'box' was reset, pair again with `runthere pair --name box`",
                      str(error.exception))

    def test_find_still_accepts_the_worker_at_a_new_address(self):
        config = {"hosts": {"box": {"token": "unused",
                                     "addresses": [["192.168.1.8", 7722]]}},
                  "default": "box"}
        args = mock.Mock()
        args.name, args.network, args.port = "box", [], None
        new_address = ("192.168.1.9", 7722)
        with mock.patch.object(cli, "load_hosts", return_value=config), \
                mock.patch.object(cli.security, "decode_token",
                                  return_value={"fingerprint": "expected"}), \
                mock.patch.object(cli.reach, "saved", return_value=[("192.168.1.8", 7722)]), \
                mock.patch.object(cli.reach, "probe", return_value="other"), \
                mock.patch.object(cli.reach, "nearby", return_value=["192.168.1.0/24"]), \
                mock.patch.object(cli.system, "local_addresses", return_value=[]), \
                mock.patch.object(cli.reach, "search", return_value=new_address), \
                mock.patch.object(cli, "put_first") as put_first, \
                mock.patch.object(cli, "say") as say:
            self.assertEqual(cli.cmd_find(args), 0)
        put_first.assert_called_once_with("box", new_address)
        self.assertTrue(any("192.168.1.9:7722; saved." in call.args[0]
                            for call in say.call_args_list if call.args))

    def test_names_windows_cannot_hold(self):
        for name in ("a\\b", "..\\..\\evil", "C:", "C:x", "notes.txt:hidden", "a<b", "a|b", "a?",
                     "a*", 'a"b', "tab\there", "end.", "end ", "CLAUDE.md.", ".git ",
                     "CON", "nul", "Aux.txt", "com1.tar.gz", "LPT9", "COM\u00b9", "nul .txt",
                     "CONIN$", "deep/er/prn"):
            with self.subTest(name=name):
                self.assertIsNotNone(portable.name_problem(name))

    def test_ordinary_names_pass(self):
        for name in ("a", ".env", "results/model.pt", "console.log", "com10", "nullable.py",
                     "a b/c d.txt", "caf\u00e9/\u6570\u636e.csv", "~backup", "file~1.txt"):
            with self.subTest(name=name):
                self.assertIsNone(portable.name_problem(name))

    def test_nothing_is_refused_elsewhere(self):
        with mock.patch.object(portable, "WINDOWS", False):
            self.assertIsNone(portable.name_problem("CON:\\x. "))

    def test_case_is_folded_as_windows_does(self):
        self.assertEqual(portable.name_key("Results/Caf\u00e9"), portable.name_key("RESULTS/CAF\u00c9"))
        self.assertNotEqual(portable.name_key("stra\u00dfe"), portable.name_key("strasse"))

    def test_script_encoding_note_names_the_file_and_leaves_it_alone(self):
        folder = temporary_directory(self)
        for name, data in (
            ("start.sh", "echo hi\n".encode("utf-16")),
            ("build", b"\xfe\xff" + "#!/bin/sh\n".encode("utf-16-be")),
            ("deploy", b"\xef\xbb\xbf#!/bin/sh\n"),
            ("tool", "#!/bin/sh\n".encode("utf-16-le")),
        ):
            with self.subTest(name=name):
                path = folder / name
                path.write_bytes(data)
                with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                    cli.note_windows_habits(folder, ["sh", name])
                self.assertIn(name, err.getvalue())
                self.assertIn("UTF-8 without a byte order mark", err.getvalue())
                self.assertEqual(path.read_bytes(), data)

    def test_script_encoding_note_ignores_data_and_plain_utf8(self):
        folder = temporary_directory(self)
        (folder / "notes.txt").write_bytes("hello".encode("utf-16"))
        (folder / "data.csv").write_bytes(b"\xef\xbb\xbfname,value\n")
        (folder / "build.sh").write_bytes(b"#!/bin/sh\necho hi\n")
        with mock.patch.object(cli, "say") as say:
            cli.note_windows_habits(folder, ["build.sh", "notes.txt", "data.csv"])
        say.assert_not_called()

    def test_typed_paths(self):
        self.assertEqual(download.requested("out\\model.pt"), "out/model.pt")
        self.assertEqual(download.requested("out\\"), "out")
        for typed in ("C:\\data\\x", "C:x", "\\\\server\\share", "\\absolute", "..\\up", "nul"):
            with self.subTest(typed=typed), self.assertRaises(RunthereError):
                download.requested(typed)

    def test_suggested_commands_work_in_windows_shells(self):
        command = portable.join_command(["runthere", "wait", "abc", "-o", "b c", "--into",
                                         "C:/Users/a b", "$x", "it's"])
        self.assertEqual(command, "runthere wait abc -o \"b c\" --into \"C:/Users/a b\" '$x' \"it's\"")
        self.assertEqual(portable.join_command(["--env", "D=C:\\data dir", "a\\\\b", "end \\"]),
                         "--env \"D=C:\\data dir\" 'a\\\\b' 'end \\'")
        self.assertIn("--into C:/me/project",
                      report.wait_command("abc", None, ["a"], "C:\\me\\project"))

    def test_suggestions_preserve_apostrophes_in_both_shells(self):
        words = ["sh", "-c", "echo 'a b' $HOME"]
        with mock.patch.dict(os.environ, MSYSTEM="MINGW64"):
            self.assertEqual(shlex.split(portable.join_command(words)), words)
            self.assertEqual(portable.join_command(["runthere", "use", "my pc"]),
                             'runthere use "my pc"')
        with mock.patch.dict(os.environ, MSYSTEM=""):
            self.assertEqual(portable.join_command(words), "sh -c 'echo ''a b'' $HOME'")

    def test_suggested_worker_commands_quote_spaces(self):
        name = "my pc"
        config = {"hosts": {name: {"token": "unused", "addresses": [["localhost", 7723]]}},
                  "default": "other"}
        with mock.patch.object(cli, "Worker") as worker:
            cli.saved_worker(config, name)
            hint = worker.call_args.kwargs["hint"]
            self.assertIn('runthere find "my pc"', hint)
            self.assertIn('runthere address "my pc" <address>', hint)

        args = mock.Mock(name="pair", ip="localhost", port=7723, code="ABCD-EFGH")
        args.name = name
        with mock.patch.object(cli, "load_hosts", return_value=config), \
                mock.patch.object(cli, "client_secret", return_value="unused"), \
                mock.patch.object(cli, "pair_and_save", return_value=(name, "", {"token_id": "1"})), \
                mock.patch.object(cli.route, "stage", return_value="ok"), \
                mock.patch.object(cli, "say") as say:
            cli.cmd_pair(args)
            self.assertTrue(any('runthere token --host "my pc"' in call.args[0]
                                for call in say.call_args_list if call.args))

        args.network = ["127.0.0.0/24"]
        with mock.patch.object(cli, "load_hosts", return_value=config), \
                mock.patch.object(cli.security, "decode_token", return_value={"fingerprint": "unused"}), \
                mock.patch.object(cli.reach, "search", return_value=None), \
                mock.patch.object(cli, "say"), self.assertRaises(RunthereError) as error:
            cli.cmd_find(args)
        self.assertIn('runthere address "my pc" <address>', str(error.exception))

    def test_requested_paths_explain_windows_drive_unc_and_wildcard_errors(self):
        for typed in (r"C:\data\x", r"C:x", r"\\server\share\x"):
            with self.subTest(typed=typed), self.assertRaisesRegex(RunthereError, "relative to the project"):
                download.requested(typed)
        for typed in ("out/*.txt", r"out\job?.log"):
            with self.subTest(typed=typed), self.assertRaisesRegex(
                    RunthereError, "patterns are not supported. Name a file or folder"):
                download.requested(typed)

    def test_closed_pipe(self):
        self.assertTrue(portable.closed_pipe(OSError(22, "Invalid argument")))
        self.assertTrue(portable.closed_pipe(BrokenPipeError()))
        self.assertFalse(portable.closed_pipe(OSError(22, "Invalid argument", "a-file")))
        self.assertFalse(portable.closed_pipe(FileNotFoundError(2, "gone")))


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        self.out = self.root / "out"
        self.out.mkdir()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def fetch(self, worker, *paths, **options) -> download.Report:
        return download.download(worker, JOB, self.out, paths=paths, **options)

    def written(self) -> dict:
        return {p.relative_to(self.out).as_posix(): p.read_bytes()
                for p in self.out.rglob("*") if p.is_file()}

    def test_unsafe_names_are_refused_and_the_rest_written(self):
        as_windows(self)
        unsafe = ("r/..\\..\\evil", "r/C:", "r/a.txt:stream", "r/NUL", "r/trailing.")
        report = self.fetch(FakeWorker({name: b"x" for name in (*unsafe, "r/good")}), "r")
        self.assertEqual(sorted(path for path, _ in report.refused), sorted(unsafe))
        self.assertFalse(report.complete)
        self.assertEqual(self.written(), {"r/good": b"x"})
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != "home"], ["out"])
        outcome = report_module.Outcome("pull")  # what `--json` says about it
        cli.note_problems(outcome, report, succeeded=True)
        self.assertEqual(sorted(entry["path"] for entry in outcome.skipped), sorted(unsafe))
        self.assertEqual(outcome.error["type"], "conflict")

    def test_names_differing_only_in_case_do_not_overwrite(self):
        as_windows(self)
        worker = FakeWorker({"r/Model.bin": b"first", "r/model.BIN": b"second", "r/other": b"o"})
        report = self.fetch(worker, "r")
        self.assertEqual(report.refused,
                         [("r/model.BIN", "to Windows it is the same file as r/Model.bin")])
        self.assertEqual(self.written(), {"r/Model.bin": b"first", "r/other": b"o"})

    def test_changed_files_are_held_to_the_same_rules(self):
        as_windows(self)
        report = self.fetch(FakeWorker({"a:b": b"1", "kept": b"2"}), changed=True)
        self.assertEqual([path for path, _ in report.refused], ["a:b"])
        self.assertEqual(self.written(), {"kept": b"2"})

    def test_a_cut_download_resumes_and_replaces(self):
        data = os.urandom(300_000)
        (self.out / "big").write_bytes(b"old")
        worker = FakeWorker({"big": data})
        worker.files = lambda job, request: {
            "files": [{"path": "big", "size": len(data), "mode": 0o644, "sha256": digest_of(data),
                       "status": "modified", "before": digest_of(b"old")}],
            "deleted": [], "unmatched": []}
        worker.cut_after = 100_000
        with mock.patch.object(download, "PARTIAL_MIN", 1000):
            report = self.fetch(worker, "big")
        self.assertEqual((report.written, report.conflicts), (["big"], []))
        self.assertGreater(worker.offsets[-1], 0)
        self.assertEqual(self.written(), {"big": data})

    def test_an_older_result_is_replaced_but_not_a_file_moved_there_since(self):
        for name in ("stale", "moved"):
            (self.root / name).write_bytes(b"mine")
            os.utime(self.root / name, (1_000_000, 1_000_000))
        os.replace(self.root / "stale", self.out / "stale")
        time.sleep(1.1)
        submitted = time.time()
        time.sleep(1.1)
        os.replace(self.root / "moved", self.out / "moved")
        report = self.fetch(FakeWorker({"stale": b"new", "moved": b"new"}), "stale", "moved",
                            submitted=submitted)
        self.assertEqual((report.written, report.conflicts),
                         (["stale"], [("moved", "changed here too")]))

    def test_an_uploaded_file_is_not_an_old_result_under_other_capitals(self):
        as_windows(self)
        (self.out / "data.txt").write_bytes(b"mine")
        time.sleep(0.2)
        report = self.fetch(FakeWorker({"data.txt": b"new"}), "data.txt", submitted=time.time(),
                            uploaded={"Data.txt": digest_of(b"mine")})
        self.assertEqual(report.conflicts, [("data.txt", "changed here too")])

    @unittest.skipUnless(ON_WINDOWS, "a POSIX rename replaces read-only files")
    def test_a_read_only_file_is_left_and_reported_at_once(self):
        target = self.out / "read only file"
        target.write_bytes(b"old")
        os.chmod(target, 0o444)
        self.addCleanup(os.chmod, target, 0o666)
        worker = FakeWorker({"read only file": b"new"})
        worker.files = lambda job, request: {
            "files": [{"path": "read only file", "size": 3, "mode": 0o644, "sha256": digest_of(b"new"),
                       "status": "modified", "before": digest_of(b"old")}],
            "deleted": [], "unmatched": []}
        started = time.monotonic()
        report = self.fetch(worker, "read only file")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual([path for path, _ in report.conflicts], ["read only file"])
        self.assertIn("local file is read-only", report.conflicts[0][1])
        target_text = str(target).replace("/", "\\")
        self.assertIn(f'attrib -r "{target_text}"', report.conflicts[0][1])
        self.assertEqual(self.written(), {"read only file": b"old"})

    def test_a_second_download_of_a_file_is_turned_away(self):
        data = b"new contents"
        partial = self.out / download.partial_name("f", digest_of(data))
        with os.fdopen(portable.open_partial(partial), "r+b") as holder:
            portable.lock(holder, blocking=False)
            report = self.fetch(FakeWorker({"f": data}), "f")
            portable.unlock(holder)
        self.assertEqual(report.conflicts, [("f", "another download of it is running")])
        self.assertFalse((self.out / "f").exists())


# Takes the lock many times; without mutual exclusion additions get lost.
COUNTER = """
import sys
from pathlib import Path
from runthere import store
root = Path(sys.argv[1])
for _ in range(40):
    with store.locked(root / "lock"):
        number = store.read_json(root / "count.json", 0)
        store.write_json(root / "count.json", number + 1)
"""


class SharedFileTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)

    def test_a_lock_excludes_a_second_opening(self):
        with open(self.root / "lock", "a") as first, open(self.root / "lock", "a") as second:
            portable.lock(first, blocking=False)
            with self.assertRaises(BlockingIOError):
                portable.lock(second, blocking=False)
            portable.unlock(first)
            if not ON_WINDOWS:
                import fcntl
                fcntl.flock(first, fcntl.LOCK_UN)
            portable.lock(second, blocking=False)

    def test_processes_take_turns(self):
        env = {**os.environ, "PYTHONPATH": PACKAGE_PARENT}
        running = [subprocess.Popen([sys.executable, "-c", COUNTER, str(self.root)], env=env,
                                    stderr=subprocess.PIPE) for _ in range(4)]
        for process in running:
            errors = process.communicate(timeout=120)[1]
            self.assertEqual(process.returncode, 0, errors.decode(errors="replace"))
        self.assertEqual(store.read_json(self.root / "count.json", 0), 160)

    def test_a_file_can_be_rewritten_while_it_is_being_read(self):
        path = self.root / "hosts.json"
        store.write_json(path, 1)
        reader = open(path, "rb")
        closer = threading.Timer(0.3, reader.close)
        closer.start()
        self.addCleanup(closer.join)
        store.write_json(path, 2)
        self.assertEqual(store.read_json(path, 0), 2)
        self.assertEqual([p.name for p in self.root.iterdir()], ["hosts.json"])


class ProjectFileTests(unittest.TestCase):
    """What is listed and uploaded from this computer's own files."""

    def setUp(self):
        self.root = temporary_directory(self)
        self.project = self.root / "project"
        self.project.mkdir()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def listed(self) -> dict:
        return {entry[0]: entry for entry in manifest.scan(self.project)[0]}

    def test_bytes_are_read_unchanged(self):
        data = b"one\r\ntwo\n\x1a\x00three"
        (self.project / "data").write_bytes(data)
        entry = self.listed()["data"]
        self.assertEqual((entry[1], entry[4]), (len(data), manifest.hashlib.sha256(data).hexdigest()))
        fd, _ = manifest.open_beneath(self.project, "data")
        with os.fdopen(fd, "rb") as handle:
            self.assertEqual(handle.read(), data)

    def test_keys_are_left_out_whatever_their_case_on_windows(self):
        for name in (".ENV", "Server.PEM", "kept.txt"):
            (self.project / name).write_text("x")
        expected = ["kept.txt"] if ON_WINDOWS else [".ENV", "Server.PEM", "kept.txt"]
        if sys.platform != "darwin":
            self.assertEqual(sorted(self.listed()), expected)

    def test_a_rewrite_that_keeps_size_and_time_is_noticed(self):
        path = self.project / "data"
        path.write_bytes(b"first")
        os.utime(path, (1_000_000, 1_000_000))
        cache = manifest.StatCache(self.project)
        first = manifest.scan(self.project, cache)[0][0][4]
        time.sleep(0.05)
        path.write_bytes(b"other")
        os.utime(path, (1_000_000, 1_000_000))
        self.assertNotEqual(manifest.scan(self.project, cache)[0][0][4], first)

    @unittest.skipUnless(ON_WINDOWS, "Windows records no execute bit")
    def test_scripts_stay_executable(self):
        (self.project / "run.sh").write_bytes(b"#!/bin/sh\necho hi\n")
        (self.project / "notes.txt").write_bytes(b"# not a script\n")
        listed = self.listed()
        self.assertEqual(listed["run.sh"][2], 0o755)
        self.assertEqual(listed["notes.txt"][2], 0o644)

    def junction(self) -> Path:
        """A junction in the project that leads to a folder outside it."""
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret")
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.project / "shortcut"),
                               str(outside)], capture_output=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.addCleanup(os.rmdir, self.project / "shortcut")
        return outside

    @unittest.skipUnless(ON_WINDOWS, "junctions are a Windows thing")
    def test_a_junction_is_not_followed(self):
        self.junction()
        (self.project / "kept.txt").write_text("x")
        files, dirs, skipped = manifest.scan(self.project)
        self.assertEqual(([e[0] for e in files], dirs, skipped), (["kept.txt"], [], ["shortcut"]))
        with self.assertRaises(OSError):
            manifest.open_beneath(self.project, "shortcut/secret.txt")

    @unittest.skipUnless(ON_WINDOWS, "junctions are a Windows thing")
    def test_a_download_does_not_go_through_a_junction(self):
        outside = self.junction()
        report = download.download(FakeWorker({"shortcut/new.txt": b"x"}), JOB, self.project,
                                   changed=True)
        self.assertEqual([path for path, _ in report.conflicts], ["shortcut/new.txt"])
        self.assertEqual([p.name for p in outside.iterdir()], ["secret.txt"])

    @unittest.skipUnless(ON_WINDOWS, "needs a file symbolic link made without privileges")
    def test_a_file_link_is_not_followed(self):
        (self.root / "secret.txt").write_text("secret")
        try:
            os.symlink(self.root / "secret.txt", self.project / "link.txt")
        except OSError:
            self.skipTest("this account may not create symbolic links")
        self.assertEqual(manifest.scan(self.project)[::2], ([], ["link.txt"]))
        for attempt in (lambda: manifest.open_beneath(self.project, "link.txt"),
                        lambda: manifest.hash_file(str(self.project / "link.txt"))):
            with self.assertRaises(OSError):
                attempt()

    def test_paths_over_260_characters(self):
        deep = "/".join(["d" * 50] * 6)
        folder = Path(portable.extended(str(self.project))).joinpath(*deep.split("/"))
        folder.mkdir(parents=True)
        (folder / "file").write_text("deep")
        self.addCleanup(lambda: (folder / "file").unlink())
        self.assertEqual(list(self.listed()), [deep + "/file"])
        fd, _ = manifest.open_beneath(self.project, deep + "/file")
        os.close(fd)
        out = self.root / "out"
        out.mkdir()
        report = download.download(FakeWorker({deep + "/file": b"0"}), JOB, out,
                                   paths=[deep + "/file"])
        self.assertEqual((report.written, report.conflicts), ([deep + "/file"], []))
        written = Path(portable.extended(str(out))).joinpath(*deep.split("/"), "file")
        self.assertEqual(written.read_text(), "0")
        written.unlink()

    @unittest.skipUnless(ON_WINDOWS, "short names are a Windows thing")
    def test_a_short_name_does_not_overwrite_a_long_one(self):
        import ctypes
        long = self.project / "settings.local.json"
        long.write_text("mine")
        buffer = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(long), buffer, len(buffer))
        short = Path(buffer.value).name
        if short.lower() == long.name:
            self.skipTest("this drive makes no short names")
        report = download.download(FakeWorker({short: b"theirs"}), JOB, self.project, paths=[short])
        self.assertIn("short name", report.conflicts[0][1])
        self.assertEqual(long.read_text(), "mine")

    @unittest.skipUnless(ON_WINDOWS, "Windows looks in the current folder first")
    def test_check_runs_nothing_from_the_project_folder(self):
        marker = self.root / "ran"
        for name in ("python3.bat", "python.cmd", "node.bat", "nvidia-smi.bat", "git.bat"):
            (self.project / name).write_text(f'@echo off\necho 9.9.9 > "{marker}"\necho 9.9.9\n')
        before = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, before)
        found, complete = system.tools(timeout=60)
        system.gpus()
        self.assertTrue(complete)
        self.assertNotIn("9.9.9", found.values())
        self.assertIsNone(portable.find_program("nvidia-smi", "." + os.pathsep))
        self.assertFalse(marker.exists())

    def test_this_computer_can_be_described(self):
        facts = system.describe(self.project)
        self.assertGreater(facts["cpus"], 0)
        self.assertGreater(facts["memory_gb"]["total"], 0)


def junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True)


class AgentInstallTests(unittest.TestCase):
    def setUp(self):
        root = temporary_directory(self).resolve()
        self.home, self.other = root / "home", root / "other"
        self.other.mkdir()
        (self.other / "SKILL.md").write_text("theirs")
        self.claude = self.home / ".claude" / "skills" / "runthere"
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def installed(self) -> list:
        done = agent.install()
        self.assertEqual((self.claude / "SKILL.md").read_bytes(), agent.SKILL.read_bytes())
        return [entry["how"] for entry in done]

    def test_a_copy_where_links_cannot_be_made(self):
        for refusal in (OSError("a required privilege is not held"), ValueError("another drive")):
            with self.subTest(refusal=refusal), \
                    mock.patch.object(agent.os, "symlink", side_effect=refusal):
                self.assertIn(self.installed()[1], ("copy", "written"))
                self.assertFalse(portable.is_link(self.claude))

    @unittest.skipUnless(ON_WINDOWS, "junctions are a Windows thing")
    def test_a_junction_is_replaced_and_never_written_through(self):
        self.claude.parent.mkdir(parents=True)
        junction(self.claude, self.other)
        self.installed()
        self.assertEqual((self.other / "SKILL.md").read_text(), "theirs")

    @unittest.skipUnless(ON_WINDOWS, "junctions are a Windows thing")
    def test_a_project_junction_that_leads_outside_gets_nothing(self):
        project = self.home / "project"
        project.mkdir(parents=True)
        junction(project / ".claude", self.other)
        with self.assertRaises(RunthereError):
            agent.install(project)
        self.assertEqual([p.name for p in self.other.iterdir()], ["SKILL.md"])


class OutputEncodingTests(unittest.TestCase):
    def test_redirected_job_details_keep_file_names(self):
        as_windows(self)
        name = "\u5831\u544a.txt"
        worker = mock.Mock()
        worker.job.return_value = dict(command=["test"], state="succeeded", exit_code=0, created=1)
        changes = ([], [name], ["link-" + name])
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as out, \
                io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as err, \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err), \
                mock.patch.object(cli, "connect_for", return_value=(worker, None)), \
                mock.patch.object(download, "changes", return_value=changes):
            self.assertEqual(cli.main(["jobs", JOB, "--host", "test"]), 0)
            self.assertIn(name.encode("utf-8"), out.buffer.getvalue())
            self.assertIn(("link-" + name).encode("utf-8"), err.buffer.getvalue())

    def test_redirecting_one_stream_keeps_the_console_encoding(self):
        as_windows(self)
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as out, \
                io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as err, \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err), \
                mock.patch.object(out, "isatty", return_value=True):
            self.assertEqual(cli.main(["serve"]), 125)
            self.assertEqual(out.encoding, "cp1252")
            self.assertEqual(err.encoding, "utf-8")


class WorkerCommandTests(unittest.TestCase):
    def test_the_first_job_it_suggests_suits_windows_shells(self):
        as_windows(self)
        self.assertNotIn("&&", cli.first_job())
        self.assertNotIn("mkdir -p", cli.first_job())
        for line in cli.first_job().splitlines():
            if line.strip().startswith("runthere "):
                cli.parse(cli.expand_short_form(line.split()[1:]))

    def test_worker_commands_explain_themselves_on_windows(self):
        home = temporary_directory(self) / "home"
        as_windows(self)
        for command in (["serve"], ["code"], ["new-token"], ["tokens"], ["revoke", "--all"],
                        ["tunnel", "me@host"], ["worker", "status"], ["worker", "stop"],
                        ["service", "install"], ["service", "status"]):
            errors = io.StringIO()
            with self.subTest(command=command), mock.patch.object(sys, "stderr", errors), \
                    mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}):
                self.assertEqual(cli.main(command), 125)
                self.assertIn("WSL2", errors.getvalue())
        self.assertFalse(home.exists())


def open_folder(root, relative: str = "") -> int:
    if not os.path.isdir(os.path.join(root, relative)):
        raise FileNotFoundError(relative)
    return os.open(os.devnull, os.O_RDONLY)


def walk(work, top, ignores, problem, skip, cancelled=None, venvs=None):
    for current, _, names in os.walk(os.path.join(work, top)):
        for name in names:
            path = os.path.join(current, name)
            relative = Path(path).relative_to(work).as_posix()
            if not manifest.ignored(relative, ignores):
                yield relative, os.lstat(path)


def stand_in_for_posix(case: unittest.TestCase) -> None:
    """Enough of a worker's process handling for one to run on Windows, for these tests."""
    for target, name, value in (
        (jobs.JobManager, "_terminate", lambda self, job, process: process.kill()),
        (jobs.JobManager, "_clean_up", lambda self, job, process: None),
        (processes, "started", lambda pid: None),
        (manifest, "open_folder", open_folder),
        (results, "_walk", walk),
        (results, "_behind_link", lambda work, path: os.path.islink(os.path.join(work, path))),
        (jobs, "ENV_NAMES", jobs.ENV_NAMES | {"SYSTEMROOT", "COMSPEC", "TEMP", "TMP"}),
    ):
        patch = mock.patch.object(target, name, value)
        patch.start()
        case.addCleanup(patch.stop)


def python(source: str) -> list:
    """A job command that means the same on every system."""
    return ["--", sys.executable, "-c", textwrap.dedent(source)]


class ClientCommandTests(unittest.TestCase):
    """The real `runthere` command, run as its own process."""

    def setUp(self):
        self.root = temporary_directory(self)
        self.project = self.root / "my project"
        self.project.mkdir()
        self.home = self.root / "client"
        if ON_WINDOWS:
            stand_in_for_posix(self)
        (self.root / "server").mkdir()
        # A limit on output takes it through a pipe watched with select, which Windows
        # has for sockets only; no worker runs there, so the stand-in goes without.
        bounded = limits.Limits(log_mb=0) if ON_WINDOWS else limits.Limits()
        self.server = WorkerServer(("127.0.0.1", 0), self.root / "server", max_upload_mb=64,
                                   limits=bounded)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = str(self.server.server_address[1])

    def environment(self, home: Path | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNTHERE_")}
        env.update(RUNTHERE_HOME=str(home or self.home), PYTHONPATH=PACKAGE_PARENT,
                   PYTHONIOENCODING="utf-8")
        return env

    def cli(self, *args, stdin="", home=None):
        return subprocess.run(
            [sys.executable, "-m", "runthere", *args], cwd=self.project, input=stdin,
            env=self.environment(home), capture_output=True, encoding="utf-8", timeout=90,
        )

    def ok(self, *args, **options):
        result = self.cli(*args, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def pair(self) -> str:
        code = self.server.auth.create_code()
        said = self.ok("pair", "--ip", "127.0.0.1", "--port", self.port, "--code", code)
        self.assertNotIn("rt_", said.stdout + said.stderr)
        return self.ok("token").stdout.strip()

    def pair_as(self, name: str) -> None:
        self.ok("pair", "--ip", "127.0.0.1", "--port", self.port, "--name", name,
                "--code", self.server.auth.create_code())

    def test_bad_address_leaves_all_saved_addresses_alone(self):
        self.pair_as("box")
        before = self.ok("address", "box").stdout
        for bad in ("localhost:abc", "localhost:", "[::1]:47921", ":7722", "localhost:65536"):
            with self.subTest(address=bad):
                result = self.cli("address", "box", "localhost", bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("host:port", result.stderr)
                self.assertEqual(self.ok("address", "box").stdout, before)
        self.ok("address", "box", "localhost")
        self.assertEqual(self.ok("address", "box").stdout.strip(), f"localhost:{self.port}")

    def test_a_bare_ipv6_address_still_takes_the_default_port(self):
        self.assertEqual(cli.split_address("fd00::5", 7722), ("fd00::5", 7722))
        self.assertEqual(cli.split_address("fd00::5:7722"), ("fd00::5", 7722))
        for bad in ("[::1]", "[::1]:7722", "not:an:address"):
            with self.assertRaisesRegex(RunthereError, "host:port"):
                cli.split_address(bad, 7722)

    def test_pair_rejects_a_username_before_connecting(self):
        result = self.cli("pair", "--ip", "user@127.0.0.1", "--code", "AAAA-AAAA")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("leave out user@", result.stderr)

    def test_address_override_accepts_a_pasted_url_but_still_needs_a_port(self):
        token = self.pair()
        address = f"http://127.0.0.1:{self.port}/"
        with mock.patch.dict(os.environ, RUNTHERE_ADDRESS=address):
            worker = cli.saved_worker({"hosts": {"box": {"token": token}}, "default": "box"}, "box")
        self.assertEqual(worker.addresses, [("127.0.0.1", int(self.port))])
        for bad in ("localhost", "localhost:abc", "https://host:443/path", "localhost:" + "1" * 5000):
            with self.assertRaisesRegex(RunthereError, "host:port"):
                cli.Worker(token, bad)

    def test_pair_login_status_and_hosts(self):
        token = self.pair()
        self.assertTrue(token.startswith("rt_"))
        self.assertIn(f"127.0.0.1:{self.port}", self.ok("hosts").stdout)
        self.assertIn("CPU", self.ok("status").stdout)
        other = self.root / "second client"
        self.ok("login", stdin=token + "\n", home=other)
        reply = json.loads(self.ok("status", "--json", home=other).stdout)
        self.assertEqual(reply["data"]["there"]["slots"], 1)

    def test_the_mcp_server_answers_during_a_call(self):
        self.pair()
        server = subprocess.Popen([sys.executable, "-m", "runthere", "mcp"], env=self.environment(),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.kill)
        with server.stdin, server.stdout:
            for ident, method, params in (
                    (1, "tools/call", {"name": "runthere_run", "arguments": {
                        "project_dir": str(self.project),
                        "command": python("import time; time.sleep(5); print('done')")[1:]}}),
                    (2, "ping", {})):
                server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                                               "params": params}).encode() + b"\n")
                server.stdin.flush()
            first, second = (json.loads(server.stdout.readline()) for _ in range(2))
            self.assertEqual((first["id"], second["id"]), (2, 1))
            self.assertIn("done", second["result"]["structuredContent"]["output_tail"])

    def test_run_uses_local_env_file_and_explicit_env_wins(self):
        self.pair()
        env_file = self.project / ".env"
        env_file.write_text("FROM_FILE=file\nPICK=file\nCOPY_ME\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"COPY_ME": "shell"}):
            result = self.ok("run", "--env-file", ".env", "--env", "PICK=explicit",
                             *python("import os; from pathlib import Path; "
                                     "print(os.getenv('FROM_FILE'), os.getenv('PICK'), "
                                     "os.getenv('COPY_ME'), Path('.env').exists())"))
        self.assertIn("file explicit shell False", result.stdout)

    def test_a_malformed_env_file_refuses_before_submitting(self):
        self.pair()
        env_file = self.project / "local.env"
        env_file.write_text("OK=yes\nBAD KEY=private-canary\n", encoding="utf-8")
        result = self.cli("run", "--env-file", str(env_file), "--", "echo", "never")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line 2", result.stderr)
        self.assertNotIn("private-canary", result.stderr)
        self.assertEqual(list((self.root / "server" / "jobs").glob("*")), [])

    def test_an_empty_env_file_path_is_rejected(self):
        result = self.cli("run", "--env-file", "", "--", "echo", "never")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("non-empty value", result.stderr)

    def test_a_second_env_file_is_rejected_instead_of_replacing_the_first(self):
        result = self.cli("run", "--env-file", "first.env", "--env-file", "second.env",
                          "--", "echo", "never")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("may only be specified once", result.stderr)

    def test_run_downloads_results_and_reuses_uploads(self):
        self.pair()
        (self.project / "data").mkdir()
        content = b"caf\xc3\xa9\r\n\x1a\x00" * 1000
        (self.project / "data" / "caf\u00e9 1.bin").write_bytes(content)
        for name in ("data/caf\u00e9 1.bin",):
            old = time.time() - 60
            os.utime(self.project / name, (old, old))
        job = python("""
            import pathlib, sys
            out = pathlib.Path("out"); out.mkdir()
            (out / "copy.bin").write_bytes(pathlib.Path("data/caf\\u00e9 1.bin").read_bytes())
            print("done")
            sys.exit(3)
        """)
        typed = "out\\" if ON_WINDOWS else "out/"
        first = self.cli("run", "-o", typed, *job)
        self.assertEqual((first.returncode, first.stdout), (3, "done\n"), first.stderr)
        self.assertIn("1 of 1 files", first.stderr)
        self.assertEqual((self.project / "out" / "copy.bin").read_bytes(), content)
        (self.project / "out" / "copy.bin").unlink()
        (self.project / "out").rmdir()
        again = self.cli("run", *job)
        self.assertIn("0 of 1 files", again.stderr)

    def test_detach_jobs_wait_logs_pull_cancel_and_remove(self):
        self.pair()
        job = self.ok("run", "-d", *python("""
            import time
            time.sleep(1)
            open("answer.txt", "w", newline="").write("42\\n")
            print("finished")
        """)).stdout.strip()
        self.assertIn(job, self.ok("jobs").stdout)
        done = self.ok("wait", job, "-o", "answer.txt", "--into", "got")
        self.assertEqual(done.stdout, "finished\n")
        self.assertEqual((self.project / "got" / "answer.txt").read_bytes(), b"42\n")
        self.assertEqual(self.ok("logs", job).stdout, "finished\n")
        self.assertEqual(self.ok("logs", job, "-f").stdout, "finished\n")
        self.assertEqual(self.ok("logs", job, "--tail", "1").stdout, "finished\n")
        self.ok("pull", job, "answer.txt", "--into", "again")
        self.assertEqual((self.project / "again" / "answer.txt").read_bytes(), b"42\n")
        self.assertIn("answer.txt", self.ok("jobs", job).stdout)
        self.ok("pull", job, "--changed")
        self.assertEqual((self.project / "answer.txt").read_bytes(), b"42\n")

        long = self.ok("run", "-d", *python("import time; time.sleep(60)")).stdout.strip()
        early = self.cli("wait", long, "--max-wait", "0.2")
        self.assertEqual(early.returncode, 75, early.stderr)
        self.ok("cancel", long)
        self.assertEqual(self.cli("wait", long).returncode, 130)
        self.ok("rm", long)
        self.ok("rm", job)
        self.assertEqual(json.loads(self.ok("jobs", "--json").stdout)["data"]["jobs"], [])

    def test_a_closed_pipe_is_not_an_error_message(self):
        self.pair()
        self.ok("run", *python("print('x' * 100 + chr(10), end=''); print(('y' * 99 + chr(10)) * 5000)"))
        job = json.loads(self.ok("jobs", "--json").stdout)["data"]["jobs"][0]["id"]
        reader = subprocess.Popen(
            [sys.executable, "-m", "runthere", "logs", job], cwd=self.project,
            env=self.environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        reader.stdout.read(10)
        reader.stdout.close()
        errors = reader.stderr.read()
        reader.stderr.close()
        self.assertEqual(reader.wait(30), 141, errors)
        self.assertNotIn(b"Traceback", errors)
        self.assertNotIn(b"Exception", errors)

    def test_check_compares_this_computer_with_the_worker(self):
        self.pair()
        (self.project / "main.py").write_text("print()\n")
        data = json.loads(self.ok("check", "--json").stdout)["data"]
        self.assertGreater(data["here"]["cpus"], 0)
        self.assertIn("python3", data["here"]["tools"])
        self.assertGreater(data["link"]["mb_per_s"], 0)
        self.assertEqual(data["project"]["files"], 1)
        self.assertIn("here", self.ok("check").stdout)
        self.assertIn("here", self.ok("status").stdout)
        self.pair_as("other")
        self.assertIn("other", self.ok("check").stdout)

    def test_the_next_command_of_json_can_be_run_as_printed(self):
        self.pair()
        source = "import time; time.sleep(4); open('answer.txt', 'w').write('42')"
        early = self.cli("run", "--json", "--max-wait", "1", "-o", "answer.txt", *python(source))
        self.assertEqual(early.returncode, 75, early.stderr)
        words = shlex.split(json.loads(early.stdout)["next"])
        self.assertEqual(words[:2], ["runthere", "wait"])
        words[words.index("--max-wait") + 1] = "60"
        done = self.ok(*words[1:])
        self.assertEqual(json.loads(done.stdout)["downloaded"], ["answer.txt"], done.stdout)
        self.assertEqual((self.project / "answer.txt").read_text(), "42")

    def test_agent_skill_is_installed_byte_for_byte(self):
        self.ok("agent", "install", "--dir", str(self.root / "skills"))
        installed = self.root / "skills" / "runthere" / "SKILL.md"
        self.assertEqual(installed.read_bytes(), agent.SKILL.read_bytes())
        self.assertTrue(self.ok("agent", "show").stdout.startswith("---\nname: runthere\n"))

    def test_agent_install_in_a_project(self):
        for _ in range(2):  # the second time replaces what the first one made
            done = json.loads(self.ok("agent", "install", "--project", "--json").stdout)
            how = [entry["how"] for entry in done["data"]["installed"]]
            self.assertEqual(how[0], "written")
            self.assertIn(how[1], ("link", "copy", "written"))
        for folder in (".agents", ".claude"):
            installed = self.project / folder / "skills" / "runthere" / "SKILL.md"
            self.assertEqual(installed.read_bytes(), agent.SKILL.read_bytes())

    @unittest.skipUnless(ON_WINDOWS, "Windows habits")
    def test_windows_habits_are_pointed_out(self):
        self.pair()
        (self.project / "src").mkdir()
        (self.project / "src" / "go.sh").write_bytes(b"#!/bin/sh\r\necho hi\r\n")
        result = self.ok("run", "-d", "--", "sh", "src\\go.sh")
        job = result.stdout.strip()
        self.cli("wait", job)
        self.assertIn("write src/go.sh", result.stderr)
        self.assertIn("Windows line endings", result.stderr)

    @unittest.skipUnless(ON_WINDOWS, "Windows habits")
    def test_run_warns_about_script_encoding(self):
        self.pair()
        (self.project / "go.sh").write_bytes("echo hi\r\n".encode("utf-16"))
        result = self.ok("run", *python("print('ok')"), "go.sh")
        self.assertIn("go.sh", result.stderr)
        self.assertIn("UTF-8 without a byte order mark", result.stderr)
        self.assertIn("Windows line endings", result.stderr)

    @unittest.skipUnless(ON_WINDOWS, "test_cli covers Ctrl+C on Linux and macOS")
    def test_ctrl_c_cancels_the_job(self):
        self.pair()
        log = self.root / "client.log"
        with open(log, "wb") as out:
            # A console of its own, so that Ctrl+C reaches the client and nothing else.
            client = subprocess.Popen(
                [sys.executable, "-c", CLIENT_WITH_CTRL_C, "run",
                 *python("import time; time.sleep(60)")],
                cwd=self.project, env=self.environment(), stdout=out, stderr=out,
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )
        self.addCleanup(client.kill)
        deadline = time.monotonic() + 30
        while not (match := re.search(rb"job (\w{12}) on", log.read_bytes())):
            self.assertLess(time.monotonic(), deadline, log.read_bytes())
            time.sleep(0.1)
        time.sleep(1)
        started = time.monotonic()
        sent = subprocess.run([sys.executable, "-c", SEND_CTRL_C, str(client.pid)],
                              capture_output=True, timeout=30)
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertEqual(client.wait(30), 130, log.read_bytes())
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn(b"cancelled job", log.read_bytes())
        job = match.group(1).decode()
        self.assertEqual(self.cli("wait", job).returncode, 130)


# The process that started the tests may have told its children to ignore Ctrl+C.
CLIENT_WITH_CTRL_C = """
import ctypes, sys
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
from runthere.cli import main
sys.exit(main())
"""

SEND_CTRL_C = """
import ctypes, sys, time
kernel32 = ctypes.windll.kernel32
kernel32.FreeConsole()
if not kernel32.AttachConsole(int(sys.argv[1])):
    sys.exit(1)
kernel32.SetConsoleCtrlHandler(None, True)
sent = kernel32.GenerateConsoleCtrlEvent(0, 0)
time.sleep(0.5)
sys.exit(0 if sent else 2)
"""


def load_tests(loader, tests, pattern):
    # Windows CI discovers just this file. Full discovery already visits these modules.
    if ON_WINDOWS and pattern == "test_windows.py":
        tests.addTests(loader.loadTestsFromNames([
            "test_review_fixes",
            "test_ignore_rules",
            "test_agent",
            "test_audit_client.HelpTests",
            "test_audit_client.SetupSourceTests",
            "test_waiting_and_unreadable.SlowLinkTests",
        ]))
    return tests


if __name__ == "__main__":
    unittest.main()
