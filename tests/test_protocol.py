"""The upload endpoints of the worker, spoken to directly."""

import errno
import gzip
import json
import shutil
import threading
import time
import unittest
from unittest import mock

from workercase import WorkerCase, frames, job_body, manifest_of, sha

from runthere import RunthereError, blobs, server
from runthere import jobs as jobs_module

SLEEP = ["sleep", "30"]


class JobRequestTests(WorkerCase):
    def submit(self, worker, files=(), dirs=(), **fields):
        return self.post(worker, "/v1/jobs", job_body(files, dirs, **fields))

    def upload(self, worker, *contents: bytes):
        return self.post(worker, "/v1/blobs", frames(*contents))

    def test_missing_then_upload_then_job(self):
        worker = self.worker()
        files = manifest_of(b"hello\n", b"hello\n", b"")
        command = ["cat", "f0", "f1", "f2"]
        status, reply = self.submit(worker, files, command=command)
        self.assertEqual((status, reply), (200, {"missing": [[sha(b"hello\n"), 0]]}))
        self.assertEqual(self.server.jobs.jobs, {})
        self.assertEqual(self.upload(worker, b"hello\n"),
                         (200, {"stored": [sha(b"hello\n")], "failed": []}))
        status, reply = self.submit(worker, files, ["empty"], command=command)
        self.assertEqual(status, 201)
        job = reply["job"]
        self.assertEqual(self.wait(worker, job["id"])["state"], "succeeded")
        self.assertEqual(worker.read_log(job["id"], 0)[0], b"hello\nhello\n")
        self.assertTrue((self.work(job["id"]) / "empty").is_dir())
        record = json.loads((self.server.jobs.directory(job["id"]) / "files.json").read_text())
        self.assertEqual(record[0], ["f0", 6, sha(b"hello\n"), 1_000_000_000])
        self.assertEqual([line[0] for line in record], ["f0", "f1", "f2"])

    def test_hostile_manifests_create_nothing(self):
        worker = self.worker()
        ok = manifest_of(b"x")[0]
        bad = [
            {"files": [["../escape", *ok[1:]]]},
            {"files": [["/etc/passwd", *ok[1:]]]},
            {"files": [ok, ok]},
            {"files": [ok], "dirs": ["f0"]},
            {"files": [[*ok[:4], "nothex"]]},
            {"files": [["f0", -1, *ok[2:]]]},
            {"files": "f0"},
            {"dirs": ["a/../.."]},
            {"command": []},
            {"command": "ls"},
            {"env": {"BAD KEY": "1"}},
            {"env": ["A"]},
            {"timeout": True},
            {"timeout": -1},
            {"no_queue": "yes"},
            {"submit_id": "short"},
            {"submit_id": None},
            {"project": 5},
        ]
        for fields in bad:
            status, reply = self.post(worker, "/v1/jobs", job_body(**fields))
            self.assertEqual(status, 400, (fields, reply))
            self.assertIn("error", reply)
        self.assertEqual(self.server.jobs.jobs, {})
        self.assertEqual(list((self.root / "server" / "jobs").iterdir()), [])

    def test_hostile_bodies(self):
        worker = self.worker()
        good = job_body()
        deep = b'{"files": ' + b"[" * 500_000
        for body in (b"plain text", good[:-4], good + b"more", gzip.compress(deep),
                     gzip.compress(b"[1]"), gzip.compress(b"\xff\xfe\x00"), b""):
            status, reply = self.post(worker, "/v1/jobs", body)
            self.assertEqual(status, 400, (body[:40], reply))
        self.assertEqual(self.server.jobs.jobs, {})

    def test_a_manifest_bomb_is_refused(self):
        worker = self.worker()
        with mock.patch.object(server, "MAX_MANIFEST", 1 << 20):
            status, reply = self.post(worker, "/v1/jobs", gzip.compress(bytes(64 << 20), 9))
        self.assertEqual(status, 413, reply)
        with mock.patch.object(server, "MAX_MANIFEST_BODY", 100):
            status, reply = self.post(worker, "/v1/jobs", bytes(101))
        self.assertEqual(status, 413, reply)

    def test_declared_sizes_are_limited(self):
        worker = self.worker()
        big = bytes(3 << 20)
        # One content, listed often enough, still fills a job folder.
        status, reply = self.submit(worker, manifest_of(big, big, big))
        self.assertEqual(status, 413, reply)
        self.assertIn("over the worker's", reply["error"])

    def test_no_room_on_disk(self):
        worker = self.worker()
        usage = shutil.disk_usage(self.root)._replace(free=(1 << 30) - 1)
        with mock.patch.object(server.shutil, "disk_usage", return_value=usage):
            status, reply = self.submit(worker)
        self.assertEqual(status, 507, reply)
        self.assertEqual(self.server.jobs.jobs, {})

    def full_disk_when(self, wanted):
        """Fail the writing of job records that `wanted` picks, as a full disk would."""
        original = jobs_module.write_json

        def write_json(path, data):
            if wanted(data):
                raise OSError(errno.ENOSPC, "No space left on device")
            original(path, data)

        return mock.patch.object(jobs_module, "write_json", write_json)

    def test_a_disk_that_fills_leaves_no_half_made_job(self):
        worker = self.worker()
        with self.full_disk_when(lambda data: True):
            status, reply = self.submit(worker)
        self.assertEqual(status, 507, reply)
        self.assertEqual(self.server.jobs.jobs, {})
        self.assertEqual(list((self.root / "server" / "jobs").iterdir()), [])
        self.assertEqual(self.submit(worker)[0], 201)

    def test_a_disk_that_fills_does_not_strand_a_queued_job(self):
        worker = self.worker()
        with self.full_disk_when(lambda data: data["state"] == "queued"):
            status, reply = self.submit(worker)
            self.assertEqual(status, 201, reply)
            self.assertEqual(self.wait(worker, reply["job"]["id"])["state"], "succeeded")

    def test_replies_are_sent_without_holding_the_tokens_blobs(self):
        worker = self.worker()
        token_id = next(iter(self.server.auth.list_tokens()))
        original = server.Handler._json
        free = []

        def try_lock():
            lock = self.server.blobs.lock(token_id)
            got = lock.acquire(blocking=False)
            if got:
                lock.release()
            free.append(got)

        def reply(handler, *args, **kwargs):
            # From another thread: a slow reader must not hold up this token's uploads.
            thread = threading.Thread(target=try_lock)
            thread.start()
            thread.join()
            original(handler, *args, **kwargs)

        with mock.patch.object(server.Handler, "_json", reply):
            self.assertIn("missing", self.submit(worker, manifest_of(b"absent"))[1])
            self.assertEqual(self.submit(worker, command=SLEEP)[0], 201)
            self.assertEqual(self.submit(worker, command=SLEEP)[0], 200)
        self.assertEqual(free, [True, True, True])

    def test_dry_run_creates_nothing(self):
        worker = self.worker()
        files = manifest_of(b"content")
        self.assertEqual(self.submit(worker, files, dry_run=True),
                         (200, {"missing": [[sha(b"content"), 0]]}))
        self.upload(worker, b"content")
        self.assertEqual(self.submit(worker, files, dry_run=True), (200, {"missing": []}))
        self.assertEqual(self.server.jobs.jobs, {})

    def test_the_same_submission_is_one_job(self):
        worker = self.worker()
        status, first = self.submit(worker, command=SLEEP, submit_id="a" * 32)
        self.assertEqual(status, 201)
        ident = first["job"]["id"]
        # A repeated request gets its own job back. Only a different request that
        # asks for the same run is told that it attached to an existing one.
        for fields, existing in (({"submit_id": "a" * 32}, False),
                                 ({"submit_id": "a" * 32, "new": True}, False), ({}, True)):
            status, reply = self.submit(worker, command=SLEEP, **fields)
            self.assertEqual((status, reply["job"]["id"], reply["existing"]),
                             (200, ident, existing), fields)
        different = [{"new": True}, {"env": {"A": "1"}}, {"timeout": 60},
                     {"command": ["sleep", "31"]}, {"dirs": ["d"]}]
        for fields in different:
            status, reply = self.submit(worker, **{"command": SLEEP, **fields})
            self.assertEqual(status, 201, (fields, reply))
        for job in worker.jobs():
            worker.cancel(job["id"])
        self.wait(worker, ident)
        status, reply = self.submit(worker, command=SLEEP, submit_id="a" * 32)
        self.assertEqual((status, reply["job"]["id"]), (200, ident))
        status, reply = self.submit(worker, command=SLEEP)
        self.assertEqual(status, 201)

    def test_another_tokens_job_is_never_attached_to(self):
        first, second = self.worker(), self.worker()
        _, one = self.submit(first, command=SLEEP, submit_id="b" * 32)
        status, two = self.submit(second, command=SLEEP, submit_id="b" * 32)
        self.assertEqual(status, 201)
        self.assertNotEqual(one["job"]["id"], two["job"]["id"])

    def test_no_queue_is_refused_before_any_upload(self):
        worker = self.worker()
        self.submit(worker, command=SLEEP)
        status, reply = self.submit(worker, manifest_of(b"not sent yet"), no_queue=True)
        self.assertEqual(status, 409, reply)
        self.assertIn("busy", reply["error"])
        self.assertNotIn("missing", reply)

    def test_unfinished_jobs_are_limited(self):
        worker = self.worker()
        with mock.patch.object(server, "MAX_UNFINISHED", 2):
            for _ in range(2):
                self.assertEqual(self.submit(worker, command=SLEEP, new=True)[0], 201)
            status, reply = self.submit(worker, command=SLEEP, new=True)
        self.assertEqual(status, 409, reply)

    def test_case_insensitive_workers_reject_clashing_names(self):
        worker = self.worker()
        files = [["Readme", 0, 0o644, 1, sha(b"")], ["README", 0, 0o644, 1, sha(b"")]]
        disk_folds = self.server.fold_names  # what the worker found when it looked
        self.server.fold_names = True
        self.assertEqual(self.submit(worker, files)[0], 400)
        if not disk_folds:  # only such a disk can hold both names
            self.server.fold_names = False
            self.assertEqual(self.submit(worker, files)[0], 201)


class BlobRequestTests(WorkerCase):
    def test_a_refusal_reaches_a_client_that_is_still_sending(self):
        worker = self.worker()
        for token_id in list(self.server.auth.list_tokens()):
            self.server.auth.revoke(token_id)
        for path in ("/v1/blobs", "/v1/jobs", "/v1/nowhere"):
            status, reply = self.post(worker, path, frames(bytes(4 << 20)))
            self.assertEqual(status, 401, (path, reply))

    def test_hostile_frames_are_refused(self):
        worker = self.worker()
        gzipped = {"Content-Encoding": "gzip"}
        hostile = [
            (b"nonsense\n", {}),
            (blobs.header(sha(b"x"), 2, 0) + b"x", {}),
            (blobs.header("../../../escape".ljust(64, "x"), 1, 0) + b"x", {}),
            (b"not gzip at all", gzipped),
            (gzip.compress(frames(b"x"))[:-3], gzipped),
            (gzip.compress(bytes(100 << 20)), gzipped),
            (gzip.compress(blobs.header(sha(b"x"), 1 << 30, 0) + bytes(64 << 20)), gzipped),
        ]
        for body, headers in hostile:
            status, reply = self.post(worker, "/v1/blobs", body, headers)
            self.assertEqual(status, 400, (body[:40], reply))
        self.assertEqual([p for p in self.stored() if p.stat().st_size > 1], [])

    def test_a_request_larger_than_any_upload_is_refused(self):
        status, reply = self.post(self.worker(), "/v1/blobs", None,
                                  {"Content-Length": str(1 << 40)})
        self.assertEqual(status, 413, reply)

    def test_one_token_cannot_use_or_probe_anothers_blobs(self):
        first, second = self.worker(), self.worker()
        secret = b"private source"
        self.assertEqual(self.post(first, "/v1/blobs", frames(secret))[0], 200)
        for dry_run in (True, False):
            status, reply = self.post(second, "/v1/jobs",
                                      job_body(manifest_of(secret), dry_run=dry_run))
            self.assertEqual((status, reply), (200, {"missing": [[sha(secret), 0]]}))
        self.assertEqual(self.server.jobs.jobs, {})

    def test_revocation_during_an_upload(self):
        worker = self.worker()
        before, after = frames(b"before"), frames(b"after")

        def body():
            yield before
            deadline = time.monotonic() + 10
            while not self.stored() and time.monotonic() < deadline:
                time.sleep(0.01)
            for token_id in list(self.server.auth.list_tokens()):
                self.server.auth.revoke(token_id)
            yield after

        status, reply = self.post(worker, "/v1/blobs", body(),
                                  {"Content-Length": str(len(before + after))})
        self.assertEqual(status, 401, reply)
        self.assertEqual([p.name for p in self.stored()], [sha(b"before")])

    def test_a_token_gets_only_a_few_requests_at_once(self):
        worker = self.worker()
        token_id = next(iter(self.server.auth.list_tokens()))
        slots = [self.server.upload_slot(token_id) for _ in range(server.MAX_UPLOAD_REQUESTS)]
        for slot in slots:
            slot.__enter__()
        self.assertEqual(self.post(worker, "/v1/blobs", frames(b"x"))[0], 429)
        self.assertEqual(self.post(worker, "/v1/jobs", job_body())[0], 429)
        self.assertEqual(self.post(self.worker(), "/v1/blobs", frames(b"x"))[0], 200)
        slots.pop().__exit__(None, None, None)
        self.assertEqual(self.post(worker, "/v1/blobs", frames(b"x"))[0], 200)

    def test_cleanup_does_not_hold_up_new_connections(self):
        worker = self.worker()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def collect(*args):
            started.set()
            release.wait(20)

        with mock.patch.object(self.server.blobs, "collect", collect):
            self.server.next_purge = 0
            self.assertTrue(started.wait(5))
            self.assertIn("slots", worker.status())


class MalformedRequestTests(WorkerCase):
    """Every one of these is answered; none is left to fail inside the request thread."""

    def setUp(self):
        super().setUp()
        self.crashed: list = []
        patch = mock.patch.object(self.server, "handle_error",
                                  lambda request, address: self.crashed.append(address))
        patch.start()
        self.addCleanup(patch.stop)

    def test_pairing_requests(self):
        worker = self.worker()
        self.server.auth.create_code()
        nonce = "0" * 32
        for body in ("[" * 4000, json.dumps({"nonce": nonce, "proof": "\udc80" * 64}),
                     json.dumps({"nonce": nonce, "proof": "short"})):
            status, reply = self.post(worker, "/v1/pair", body)
            self.assertEqual(status, 400, (body[:40], reply))
        self.assertEqual(self.crashed, [])

    def test_log_positions_and_waits(self):
        worker = self.worker()
        job = self.post(worker, "/v1/jobs", job_body(command=["echo", "hi"]))[1]["job"]
        self.wait(worker, job["id"])
        self.assertEqual(worker.read_log(job["id"], 10**30)[0], b"")
        self.assertEqual(worker.read_log(job["id"], -10**30)[0], b"hi\n")
        with self.assertRaisesRegex(RunthereError, "numbers"):
            worker.read_log(job["id"], 0, float("nan"))
        self.assertEqual(self.crashed, [])

    def test_a_timeout_too_large_to_count_is_refused(self):
        worker = self.worker()
        status, reply = self.post(worker, "/v1/jobs", job_body(timeout=10**400))
        self.assertEqual(status, 400, reply)
        self.assertEqual(worker.jobs(), [])


if __name__ == "__main__":
    unittest.main()
