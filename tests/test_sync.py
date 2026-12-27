"""Incremental upload, from the client's side of a real worker."""

import errno
import os
import socket
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from workercase import WorkerCase, sha

from runthere import RunthereError, Unreachable, blobs, manifest, server, upload
from runthere.client import PinnedConnection, Worker

SLEEP = ["sleep", "30"]


class SyncCase(WorkerCase):
    def write(self, name: str, data: bytes, age: float = 60) -> Path:
        """A project file last changed `age` seconds ago, old enough to be cached."""
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        then = time.time() - age
        os.utime(path, (then, then))
        return path

    def run_job(self, worker: Worker, command=("true",), **options) -> upload.Submitted:
        sent = worker.submit(self.project, list(command), **options)
        self.assertEqual(self.wait(worker, sent.job["id"])["state"], "succeeded")
        return sent

    def content(self, sent: upload.Submitted) -> dict:
        work = self.work(sent.job["id"])
        return {path.relative_to(work).as_posix(): path.read_bytes() if path.is_file() else None
                for path in work.rglob("*")}

    @contextmanager
    def requests(self):
        """Every request the client makes, as (method, path, headers)."""
        seen: list = []
        original = Worker._request

        def record(worker, method, path, body=None, headers=None, timeout=60):
            seen.append((method, path, dict(headers or {})))
            return original(worker, method, path, body, headers, timeout)

        with mock.patch.object(Worker, "_request", record):
            yield seen

    def after_scan(self, change):
        """Change the project once the client has listed it, before anything is sent."""
        original = manifest.scan

        def scan(*args, **kwargs):
            result = original(*args, **kwargs)
            change()
            return result

        return mock.patch.object(manifest, "scan", scan)


class IncrementalTests(SyncCase):
    def test_upload_spool_reports_its_directory_and_remedy(self):
        for code in (errno.ENOSPC, errno.EFBIG, errno.EDQUOT):
            with self.subTest(code=code), \
                    mock.patch.object(upload.tempfile, "TemporaryFile", side_effect=OSError(code, os.strerror(code))), \
                    self.assertRaises(RunthereError) as caught:
                upload._send_batch(self.worker(), None, [], False, 1024, None)
            error = caught.exception
            self.assertEqual(error.kind, "transfer")
            self.assertIn(str(upload.tempfile.gettempdir()), str(error))
            self.assertIn("TMPDIR", str(error))

    def test_an_unchanged_rerun_sends_no_file_bytes(self):
        worker = self.worker()
        self.write("main.py", b"print(1)\n")
        self.write("data/big.bin", os.urandom(300_000))
        first = self.run_job(worker)
        self.assertEqual((first.files, first.sent_files, first.sent_bytes), (2, 2, 300_009))
        with self.requests() as seen:
            second = self.run_job(worker)
        self.assertEqual((second.files, second.sent_files, second.sent_bytes), (2, 0, 0))
        self.assertNotIn("/v1/blobs", [path for _, path, _ in seen])
        self.assertNotEqual(first.job["id"], second.job["id"])
        self.assertEqual(self.content(first), self.content(second))

    def test_unchanged_files_are_not_even_read(self):
        worker = self.worker()
        self.write("main.py", b"print(1)\n")
        self.run_job(worker)
        with mock.patch.object(manifest, "hash_file", side_effect=AssertionError("read again")):
            self.run_job(worker)

    def test_one_edit_sends_only_that_file(self):
        worker = self.worker()
        for name in ("a", "b", "c"):
            self.write(name, name.encode() * 1000)
        self.run_job(worker)
        self.write("b", b"edited", age=30)
        sent = self.run_job(worker)
        self.assertEqual((sent.sent_files, sent.sent_bytes), (1, 6))
        self.assertEqual(self.content(sent)["b"], b"edited")

    def test_deletions_and_renames_are_reflected(self):
        worker = self.worker()
        self.write("old/name.py", b"code")
        self.write("doomed", b"going")
        self.run_job(worker)
        (self.project / "doomed").unlink()
        (self.project / "new").mkdir()
        (self.project / "old" / "name.py").rename(self.project / "new" / "name.py")
        (self.project / "old").rmdir()
        sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"new": None, "new/name.py": b"code"})
        self.assertEqual(sent.sent_bytes, 0)

    def test_empty_things_modes_and_times_are_preserved(self):
        worker = self.worker()
        script = self.write("run.sh", b"#!/bin/sh\necho ok\n", age=86400)
        script.chmod(0o755)
        self.write("nothing", b"", age=7200)
        (self.project / "hollow" / "inner").mkdir(parents=True)
        sent = self.run_job(worker, ["./run.sh"])
        self.assertEqual(worker.read_log(sent.job["id"], 0)[0], b"ok\n")
        work = self.work(sent.job["id"])
        for name in ("run.sh", "nothing"):
            self.assertEqual((work / name).stat().st_mtime_ns,
                             (self.project / name).stat().st_mtime_ns, name)
        self.assertEqual((work / "run.sh").stat().st_mode & 0o777, 0o755)
        self.assertEqual((work / "nothing").read_bytes(), b"")
        self.assertTrue((work / "hollow" / "inner").is_dir())

    def test_secrets_and_links_stay_here(self):
        worker = self.worker()
        self.write("main.py", b"x")
        self.write(".env", b"SECRET=1")
        self.write(".runthereignore", b"*.csv\n")
        self.write("data.csv", b"1,2")
        (self.project / "link").symlink_to("/etc/hostname")
        sent = self.run_job(worker)
        self.assertEqual(sorted(self.content(sent)), [".runthereignore", "main.py"])
        self.assertEqual(sent.skipped, ["link"])

    def test_compressible_files_are_compressed_and_others_are_not(self):
        worker = self.worker()
        self.write("text", b"the same words " * 4000)
        self.write("noise", os.urandom(60_000))
        with self.requests() as seen:
            sent = self.run_job(worker)
        encodings = sorted(headers.get("Content-Encoding", "")
                           for _, path, headers in seen if path == "/v1/blobs")
        self.assertEqual(encodings, ["", "gzip"])
        lengths = sorted(int(headers["Content-Length"])
                         for _, path, headers in seen if path == "/v1/blobs")
        self.assertLess(lengths[0], 2000)
        self.assertEqual(sent.sent_bytes, 120_000)

    def test_large_projects_go_in_several_requests(self):
        worker = self.worker()
        contents = {f"f{n}": os.urandom(5000) for n in range(7)}
        for name, data in contents.items():
            self.write(name, data)
        with mock.patch.object(upload, "BATCH_BYTES", 12_000), self.requests() as seen:
            sent = self.run_job(worker)
        self.assertEqual([path for _, path, _ in seen].count("/v1/blobs"), 4)
        self.assertEqual(self.content(sent), contents)

    def test_a_project_over_the_limit_is_refused_before_uploading(self):
        worker = self.worker()
        with open(self.project / "huge", "wb") as handle:
            handle.truncate((self.max_upload_mb << 20) + 1)
        with self.requests() as seen:
            with self.assertRaisesRegex(RunthereError, "over the worker's.*runthereignore"):
                worker.submit(self.project, ["true"])
        self.assertEqual([method for method, _, _ in seen], ["GET"])


class ChangingFileTests(SyncCase):
    def test_a_file_rewritten_during_the_upload_is_sent_as_it_now_is(self):
        worker = self.worker()
        path = self.write("log", b"before")
        with self.after_scan(lambda: path.write_bytes(b"after, and longer")):
            sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"log": b"after, and longer"})
        self.assertEqual((sent.sent_files, sent.sent_bytes), (1, 17))

    def test_a_file_cut_short_during_the_upload(self):
        worker = self.worker()
        path = self.write("log", b"a long first version")
        for new in (b"short", b""):
            with self.after_scan(lambda: path.write_bytes(new)):
                sent = self.run_job(worker)
            self.assertEqual(self.content(sent), {"log": new})
            path.write_bytes(b"a long first version " + new)

    def test_a_file_appended_to_during_the_upload_is_sent_as_listed(self):
        worker = self.worker()
        path = self.write("log", b"line 1\n")

        def append():
            with open(path, "ab") as handle:
                handle.write(b"line 2\n")

        with self.after_scan(append):
            sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"log": b"line 1\n"})

    def test_a_file_deleted_or_replaced_before_the_upload_is_left_out(self):
        worker = self.worker()
        self.write("stays", b"here")
        gone = self.write("gone", b"deleted")
        swapped = self.write("swapped", b"replaced by a link")

        def change():
            gone.unlink()
            swapped.unlink()
            swapped.symlink_to("/etc/hostname")

        with self.after_scan(change):
            sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"stays": b"here"})

    def test_many_vanished_files_do_not_rewrite_the_cache_each_time(self):
        worker = self.worker()
        paths = [self.write(f"f{n}", b"x" * n) for n in range(1, 21)]
        saves = []
        original = manifest.StatCache.save

        def save(cache):
            saves.append(1)
            original(cache)

        def delete():
            for path in paths:
                path.unlink()

        with mock.patch.object(manifest.StatCache, "save", save), self.after_scan(delete):
            sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {})
        self.assertLessEqual(len(saves), 2)
        self.assertEqual(manifest.StatCache(self.project).entries, {})

    def test_a_file_that_grew_past_the_limit_is_named_and_not_sent(self):
        worker = self.worker()
        path = self.write("core.dump", b"small")
        grown = (self.max_upload_mb << 20) + 1
        with self.after_scan(lambda: path.write_bytes(bytes(grown))), self.requests() as seen:
            with self.assertRaisesRegex(RunthereError, "core.dump.*limit"):
                worker.submit(self.project, ["true"])
        self.assertNotIn("/v1/blobs", [target for _, target, _ in seen])
        self.assertEqual(worker.jobs(), [])

    def test_a_stale_cache_entry_is_caught_and_forgotten(self):
        worker = self.worker()
        path = self.write("a", b"true content")
        cache = manifest.StatCache(self.project)
        cache.store("a", path.stat(), sha(b"what it never held"))
        cache.save()
        sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"a": b"true content"})
        self.assertNotIn("a", manifest.StatCache(self.project).entries)

    def test_a_damaged_or_unwritable_cache_does_not_matter(self):
        worker = self.worker()
        self.write("a", b"one")
        cache = manifest.StatCache(self.project).path
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"{damaged")
        self.run_job(worker)
        cache.unlink()
        cache.parent.rmdir()
        cache.parent.write_bytes(b"a file where the folder belongs")
        self.assertEqual(self.content(self.run_job(worker)), {"a": b"one"})


class InterruptionTests(SyncCase):
    def cut(self, keep: int):
        """Make the first upload lose its connection after `keep` bytes of the body."""
        original = Worker.post_blobs
        cuts = [keep]

        def post(worker, body, length, compressed):
            if not cuts:
                return original(worker, body, length, compressed)
            connection = PinnedConnection(worker.host, worker.port, worker.fingerprint, 15)
            connection.connect()
            connection.putrequest("POST", "/v1/blobs")
            connection.putheader("Authorization", f"Bearer {worker.secret}")
            connection.putheader("Content-Length", str(length))
            connection.endheaders()
            connection.send(body.read(cuts.pop()))
            # Stop sending, then wait until the worker has dealt with what arrived.
            connection.sock.shutdown(socket.SHUT_WR)
            while connection.sock.recv(1 << 16):
                pass
            connection.close()
            raise Unreachable("the connection was cut")

        return mock.patch.object(Worker, "post_blobs", post)

    def test_a_partial_upload_resumes(self):
        worker = self.worker()
        data = os.urandom(3_000_000)
        self.write("weights", data)
        with mock.patch.object(blobs, "PARTIAL_MIN", 1000), self.cut(2_000_000):
            sent = self.run_job(worker)
        self.assertEqual(self.content(sent), {"weights": data})
        self.assertLess(sent.sent_bytes, 1_500_000)

    def test_a_lost_reply_does_not_create_a_second_job(self):
        worker = self.worker()
        original = Worker.post_job
        lost = [True]

        def post(worker, spec, timeout):
            reply = original(worker, spec, timeout)
            if "job" in reply and lost:
                lost.pop()
                raise Unreachable("the reply was lost")
            return reply

        with mock.patch.object(Worker, "post_job", post):
            sent = worker.submit(self.project, SLEEP, new=True)
        self.assertEqual([job["id"] for job in worker.jobs()], [sent.job["id"]])
        # It is this run's own job, so Ctrl+C must still cancel it.
        self.assertFalse(sent.existing)

    def test_an_upload_that_gets_nowhere_ends_with_the_file_names(self):
        worker = self.worker()
        self.write("stubborn.txt", b"never arrives")
        calls = []

        def swallow(worker, body, length, compressed):
            calls.append(length)
            return {"stored": [], "failed": []}

        with mock.patch.object(Worker, "post_blobs", swallow):
            with self.assertRaisesRegex(RunthereError, "stubborn.txt"):
                worker.submit(self.project, ["true"])
        self.assertLessEqual(len(calls), 4)
        self.assertEqual(worker.jobs(), [])

    def test_no_room_for_a_file_is_an_error_that_names_it(self):
        worker = self.worker()
        self.write("model.bin", b"x" * 100)
        answer = {"stored": [], "failed": [{"h": sha(b"x" * 100), "reason": "too_large"}]}
        with mock.patch.object(Worker, "post_blobs", lambda *args: answer):
            with self.assertRaisesRegex(RunthereError, "model.bin"):
                worker.submit(self.project, ["true"])

    def test_waits_its_turn_when_other_uploads_are_running(self):
        worker = self.worker()
        token_id = next(iter(self.server.auth.list_tokens()))
        self.write("a", b"one")
        slots = [self.server.upload_slot(token_id) for _ in range(server.MAX_UPLOAD_REQUESTS)]
        for slot in slots:
            slot.__enter__()
        timer = threading.Timer(0.5, lambda: [slot.__exit__(None, None, None) for slot in slots])
        timer.start()
        self.addCleanup(timer.cancel)
        self.run_job(worker)


class UnreadableFileTests(SyncCase):
    def project_of(self, *names: str) -> upload.Project:
        for name in names:
            self.write(name, name.encode())
        return upload.Project(self.project)

    def test_a_read_failure_is_an_error_and_not_a_missing_file(self):
        project = self.project_of("a", "b")
        broken = OSError(errno.EIO, "Input/output error")
        with mock.patch.object(upload.manifest, "open_beneath", side_effect=broken):
            with self.assertRaises(OSError):
                project.open("a")
        self.assertIn("a", project.files)

    def test_a_file_that_became_something_else_is_reported_as_skipped(self):
        project = self.project_of("link", "pipe", "gone")
        for name in ("link", "pipe", "gone"):
            (self.project / name).unlink()
        (self.project / "link").symlink_to("/etc/hostname")
        os.mkfifo(self.project / "pipe")
        for name in ("link", "pipe", "gone"):
            self.assertIsNone(project.open(name), name)
        self.assertEqual(project.files, {})
        self.assertEqual(project.skipped, ["link", "pipe"])


class RerunTests(SyncCase):
    def test_the_same_run_attaches_to_the_unfinished_job(self):
        worker = self.worker()
        self.write("a", b"one")
        first = worker.submit(self.project, SLEEP)
        again = worker.submit(self.project, SLEEP)
        self.assertEqual((again.existing, again.job["id"]), (True, first.job["id"]))
        self.assertFalse(first.existing)
        forced = worker.submit(self.project, SLEEP, new=True)
        self.assertFalse(forced.existing)
        self.assertNotEqual(forced.job["id"], first.job["id"])
        self.write("a", b"two", age=30)
        self.assertFalse(worker.submit(self.project, SLEEP).existing)

    def test_no_queue_is_refused_before_any_upload(self):
        worker = self.worker()
        worker.submit(self.project, SLEEP)
        self.write("a", b"not on the worker")
        with self.requests() as seen:
            with self.assertRaisesRegex(RunthereError, "busy"):
                worker.submit(self.project, ["true"], no_queue=True)
        self.assertEqual([path for _, path, _ in seen], ["/v1/status", "/v1/jobs"])


if __name__ == "__main__":
    unittest.main()
