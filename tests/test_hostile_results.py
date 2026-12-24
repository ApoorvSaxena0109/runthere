"""Attacks on the download of results: a worker that lies, and ordinary mishaps here."""

import http.client
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from test_results import JobCase
from test_results_cli import ResultCommandCase
from workercase import sha

from runthere import RunthereError, blobs, client, download, records

JOB = "0123456789ab"
EMPTY = sha(b"")


class LyingWorker:
    """Says whatever it likes about a job's files. `files` maps path to
    `(content, status, before)`."""

    def __init__(self, files, mode=0o644, stream=None, listing=None):
        self.content = {path: entry[0] for path, entry in files.items()}
        self.listing = listing or {
            "files": [{"path": path, "size": len(data), "mode": mode, "sha256": sha(data),
                       "status": status, "before": before}
                      for path, (data, status, before) in files.items()],
            "deleted": [], "unmatched": [],
        }
        self.stream = stream

    def files(self, job_id, request):
        return self.listing

    def fetch(self, job_id, entries):
        body = self.stream
        if body is None:
            body = b"".join(
                blobs.header(sha(self.content[path]), len(self.content[path]) - offset, offset)
                + self.content[path][offset:] for path, offset in entries)
        return mock.Mock(), io.BytesIO(body)

    def retrying(self):
        pass


def added(data: bytes = b"theirs\n"):
    return data, "added", None


class LocalCase(JobCase):
    """No server traffic is needed: the worker is a fake."""

    def pulled(self, worker, paths=(), changed=False, into=None, **options):
        options.setdefault("submitted", None)
        return download.download(worker, JOB, into or self.project, paths=list(paths),
                                 changed=changed, **options)

    def everything_outside(self) -> set:
        return {path for path in self.root.rglob("*")
                if not path.is_relative_to(self.project)
                and not path.is_relative_to(self.root / "server")
                and not path.is_relative_to(self.root / "home")}


class LyingWorkerTests(LocalCase):
    def test_paths_that_leave_the_destination_are_refused(self):
        before = self.everything_outside()
        for path in ("../escape", "/etc/escape", "a/../../escape", "a//escape", "./escape",
                     "a/\0escape", "", "a/..", "\udcff"):
            with self.subTest(path=path), self.assertRaises(RunthereError):
                self.pulled(LyingWorker({path: added()}), changed=True)
        self.assertEqual(self.everything_outside(), before)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_version_control_folders_under_other_spellings_are_never_written(self):
        # HFS+ ignores some invisible characters in names; NTFS (under WSL) has the
        # short name git~1 for .git.
        paths = [".GIT/hooks/a", "\u200c.git/hooks/b", ".g\u200dit/hooks/c",
                 "sub/.git\ufeff/hooks/d", "GIT~1/hooks/e", ".\u017fvn/f"]
        worker = LyingWorker({path: added() for path in paths})
        report = self.pulled(worker, changed=True)
        self.assertEqual(report.written, [])
        self.assertEqual(sorted(path for path, _ in report.skipped), sorted(paths))
        self.assertEqual(list(self.project.iterdir()), [])
        for path in paths:  # not even when asked for by name
            report = self.pulled(LyingWorker({path: added()}), [path])
            self.assertEqual(report.written, [], path)

    def test_protected_names_with_invisible_characters_are_skipped(self):
        paths = ["CLAUDE\u200c.md", "\ufeffAGENTS.md", "\u200e.claude/settings.json"]
        report = self.pulled(LyingWorker({path: added() for path in paths}), changed=True)
        self.assertEqual(report.written, [])
        self.assertEqual(len(report.skipped), 3)

    def test_changed_refuses_a_folder_that_holds_the_home_folder(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root / "users" / "me")}):
            (self.root / "users" / "me").mkdir(parents=True)
            with self.assertRaisesRegex(RunthereError, "home or root"):
                self.pulled(LyingWorker({"f": added()}), changed=True, into=self.root / "users")
        self.assertFalse((self.root / "users" / "f").exists())

    def test_set_id_bits_of_a_local_file_do_not_pass_to_the_workers_content(self):
        target = self.put("tool", b"mine\n")
        os.chmod(target, 0o6755)
        report = self.pulled(LyingWorker({"tool": (b"theirs\n", "modified", sha(b"mine\n"))}),
                             ["tool"])
        self.assertEqual(report.written, ["tool"])
        self.assertEqual(target.stat().st_mode & 0o7777, 0o755)

    def test_an_added_file_cannot_claim_what_it_replaces(self):
        self.put("empty", b"")
        worker = LyingWorker({"empty": (b"theirs\n", "added", EMPTY)})
        with self.assertRaisesRegex(RunthereError, "makes no sense"):
            self.pulled(worker, changed=True)
        self.assertEqual((self.project / "empty").read_bytes(), b"")

    def test_a_reply_nested_too_deeply_is_an_error_not_a_crash(self):
        response = mock.Mock(**{"read.return_value": b"[" * 100_000})
        worker = client.Worker.__new__(client.Worker)
        worker.host, worker.port = "h", 1
        with mock.patch.object(worker, "_request", return_value=(mock.Mock(), response)):
            with self.assertRaises(RunthereError):
                worker.files(JOB, {"changed": True})

    def test_bad_frames_write_nothing(self):
        data = b"theirs\n"
        good = blobs.header(sha(data), len(data), 0)
        streams = {
            "junk": b"junk\n", "not an object": b"[1]\n",
            "deep": b"[" * 200 + b"\n", "endless header": b"x" * 10_000,
            "other hash": blobs.header(sha(b"x"), len(data), 0) + data,
            "more bytes": blobs.header(sha(data), len(data) + 1, 0) + data + b"!",
            "offset": blobs.header(sha(data), len(data) - 1, 1) + data[1:],
            "wrong content": good + b"THEIRS\n",
            "cut": good + data[:3],
            "nothing": b"",
        }
        for name, stream in streams.items():
            with self.subTest(name), mock.patch("time.sleep"):
                with self.assertRaises(RunthereError):
                    self.pulled(LyingWorker({"f": added(data)}, stream=stream), ["f"])
                self.assertEqual(list(self.project.iterdir()), [])

    def test_what_was_written_before_a_failure_is_reported(self):
        files = {"a": added(b"a\n"), "b": added(b"b\n")}
        stream = blobs.header(sha(b"a\n"), 2, 0) + b"a\n" + b"junk\n"
        with self.assertRaisesRegex(RunthereError, r"written before that.*\ba\b"):
            self.pulled(LyingWorker(files, stream=stream), ["a", "b"])
        self.assertEqual((self.project / "a").read_bytes(), b"a\n")


class LocalWorkTests(LocalCase):
    def test_an_older_file_moved_into_place_during_the_job_is_kept(self):
        submitted = os.stat(self.project).st_ctime + 0.05
        while os.stat(self.put("clock", b"")).st_ctime <= submitted:
            pass  # until the file system's clock is past the moment of submission
        mine = self.put("notes-from-last-year", b"mine\n")  # its mtime is 2020
        os.rename(mine, self.project / "result")
        report = self.pulled(LyingWorker({"result": added()}), ["result"], submitted=submitted)
        self.assertEqual((self.project / "result").read_bytes(), b"mine\n")
        self.assertEqual([path for path, _ in report.conflicts], ["result"])

    def test_a_folder_swapped_for_a_link_during_the_download_gets_nothing(self):
        (self.project / "out").mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        worker = LyingWorker({"out/f": added()})
        honest = worker.fetch

        def swap(job_id, entries):
            (self.project / "out").rmdir()
            (self.project / "out").symlink_to(outside)
            return honest(job_id, entries)

        worker.fetch = swap
        report = self.pulled(worker, ["out/f"])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(report.written, [])
        self.assertEqual([path for path, _ in report.conflicts], ["out/f"])

    def test_a_folder_swapped_for_a_link_while_a_file_arrives_gets_nothing(self):
        (self.project / "out").mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "f").write_bytes(b"not yours\n")
        real = download._read

        def swap(response, size):
            if not (self.project / "out").is_symlink():
                os.rename(self.project / "out", self.project / "moved")
                (self.project / "out").symlink_to(outside)
            return real(response, size)

        with mock.patch.object(download, "_read", swap):
            report = self.pulled(LyingWorker({"out/f": added()}), ["out/f"])
        self.assertEqual((outside / "f").read_bytes(), b"not yours\n")
        self.assertEqual([path for path, _ in report.conflicts], ["out/f"])


class MishapTests(LocalCase):
    def test_a_pipe_where_the_partial_file_goes_is_named_in_the_report(self):
        name = download.partial_name("f", sha(b"theirs\n"))
        os.mkfifo(self.project / name)
        report = self.pulled(LyingWorker({"f": added()}), ["f"])
        self.assertEqual(report.written, [])
        self.assertIn("in the way", report.conflicts[0][1])


class UploadedTests(JobCase):
    """`before` is the worker's word; what was uploaded is known here."""

    def test_the_upload_remembers_what_it_sent(self):
        self.put("a", b"one\n")
        worker = self.worker()
        sent = worker.submit(self.project, ["true"])
        self.assertEqual(sent.manifest, {"a": sha(b"one\n")})

    def test_a_file_that_was_not_uploaded_is_not_the_jobs_to_modify(self):
        self.put("local-only", b"")
        lie = LyingWorker({"local-only": (b"theirs\n", "modified", EMPTY)})
        report = download.download(lie, JOB, self.project, changed=True, uploaded={"other": EMPTY})
        self.assertEqual((self.project / "local-only").read_bytes(), b"")
        self.assertEqual([path for path, _ in report.conflicts], ["local-only"])

    def test_a_link_here_does_not_make_an_uploaded_file_an_old_result(self):
        self.put("src/x", b"mine\n")
        (self.project / "out").symlink_to("src")
        report = download.download(LyingWorker({"out/x": added()}), JOB, self.project,
                                   paths=["out/x"], submitted=2_000_000_000,
                                   uploaded={"src/x": sha(b"mine\n")})
        self.assertEqual((self.project / "src" / "x").read_bytes(), b"mine\n")
        self.assertEqual([path for path, _ in report.conflicts], ["out/x"])


class RecordTests(LocalCase):
    def test_the_list_of_uploaded_files_is_forgotten_with_the_job_and_expires(self):
        records.save("box", JOB, self.project, 1.0, {"a": EMPTY})
        self.assertEqual(records.uploaded(JOB), {"a": EMPTY})
        self.assertEqual(records.find(JOB)["submitted"], 1.0)
        records.forget(JOB)
        self.assertIsNone(records.uploaded(JOB))
        records.save("box", JOB, self.project, 1.0, {"a": EMPTY})
        old = next((self.root / "home" / "jobs").glob("*.sent.json"))
        os.utime(old, (1_600_000_000, 1_600_000_000))
        records.save("box", "f" * 12, self.project, 2.0, {})
        self.assertIsNone(records.uploaded(JOB))
        self.assertEqual(records.uploaded("f" * 12), {})


class CommandTests(ResultCommandCase):
    def test_pull_and_wait_into_another_folder_replace_nothing_there(self):
        # The job's `data` is new (it is ignored here, so not uploaded).
        (self.project / ".runthereignore").write_text("data\n")
        _, job = self.run_job("echo theirs > data")
        other = self.root / "other"
        other.mkdir()
        (other / "data").write_text("mine\n")
        os.utime(other / "data", (1_600_000_000, 1_600_000_000))
        for command in (("pull", job, "data"), ("wait", job, "-o", "data")):
            with mock.patch("time.sleep"):
                result = self.cli(*command, "--into", str(other))
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertEqual((other / "data").read_text(), "mine\n")

    def test_a_guessed_hash_does_not_replace_a_file_that_was_never_uploaded(self):
        (self.project / ".runthereignore").write_text("local-only\n")
        (self.project / "local-only").write_bytes(b"")
        _, job = self.run_job("true")
        directory = self.server.jobs.directory(job)
        (directory / "work" / "local-only").write_text("theirs\n")
        # The worker lies about what was there before the job.
        record = json.loads((directory / "files.json").read_text())
        record.append(["local-only", 0, EMPTY, 0])
        (directory / "files.json").write_text(json.dumps(record))
        (directory / "changes.json").write_text(json.dumps(
            {"added": [], "modified": [["local-only", EMPTY]], "deleted": [], "bytes": 7,
             "unlisted": 0}))
        result = self.cli("pull", job, "--changed")
        self.assertEqual((self.project / "local-only").read_bytes(), b"", result.stderr)
        self.assertEqual(result.returncode, 125, result.stderr)


class TerminalTests(ResultCommandCase):
    ESCAPE = "\x1b]0;owned\x07"

    def test_what_the_worker_says_about_a_job_cannot_steer_the_terminal(self):
        _, job = self.run_job("true")
        for found in self.server.jobs.jobs.values():
            found.update(state="succeeded" + self.ESCAPE, exit_code="1" + self.ESCAPE)
        for command in (("jobs",), ("jobs", job)):
            result = self.cli(*command)
            self.assertNotIn("\x1b", result.stdout + result.stderr, command)
            self.assertNotIn("Traceback", result.stderr, command)

    def test_error_messages_of_the_worker_cannot_steer_the_terminal(self):
        response = mock.Mock(status=400)
        response.read.return_value = json.dumps({"error": "no" + self.ESCAPE}).encode()
        self.assertNotIn("\x1b", str(client._error_from(response)))

    def test_a_garbled_reply_cannot_steer_the_terminal(self):
        broken = http.client.BadStatusLine("HTTP" + self.ESCAPE)
        self.assertNotIn("\x1b", str(client._unreachable("h", 1, broken)))


if __name__ == "__main__":
    unittest.main()
