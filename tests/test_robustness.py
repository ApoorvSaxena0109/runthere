import errno
import io
import os
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_results import FakeWorker
from workercase import sha

from runthere import RunthereError, blobs, download, results, security
from runthere import server as server_module, store, system
from runthere.auth import WorkerAuth
from runthere.client import Worker, pair
from runthere.jobs import FINISHED, JobManager
from runthere.server import WorkerServer


def temporary_directory(case: unittest.TestCase) -> Path:
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


class ResultRobustnessTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        self.source = self.root / "job" / "work" / "results"
        self.source.mkdir(parents=True)
        (self.root / "job" / results.RECORD).write_text("[]")
        self.out = self.root / "out"
        self.out.mkdir()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def round_trip(self) -> download.Report:
        """Fetch the job's `results` folder through the listing and the frames."""
        job = self.root / "job"

        def fetch(job_id, entries):
            stream = io.BytesIO()
            for path, offset in entries:
                results.send(job, path, offset, stream.write,
                             lambda digest, size: mock.Mock())
            stream.seek(0)
            return mock.Mock(), stream

        worker = mock.Mock(files=lambda job_id, request: results.describe(job, request),
                           fetch=fetch)
        return download.download(worker, "0" * 12, self.out, paths=["results"])

    def test_hard_linked_files_survive_the_round_trip(self):
        (self.source / "one").write_text("same")
        os.link(self.source / "one", self.source / "two")
        self.round_trip()
        self.assertEqual((self.out / "results" / "two").read_text(), "same")

    def test_a_cut_download_leaves_no_partial_file(self):
        data = os.urandom(1 << 20)
        worker = FakeWorker({"big": data})
        worker.stream = blobs.header(sha(data), len(data), 0)
        worker.stream += data[: len(data) // 2]
        with mock.patch.object(download.time, "sleep"), self.assertRaises(RunthereError):
            download.download(worker, "0" * 12, self.out, changed=True)
        self.assertEqual([p for p in self.out.rglob("*") if not p.is_dir()], [])

    def test_only_the_requested_path_is_accepted(self):
        worker = FakeWorker({"results/wanted": b"x", "results/planted": b"x"})
        with self.assertRaisesRegex(RunthereError, "not asked for"):
            download.download(worker, "0" * 12, self.out, paths=["results/wanted"])

    def test_unicode_names(self):
        (self.source / "données ü.txt").write_text("ok")
        self.round_trip()
        self.assertEqual((self.out / "results" / "données ü.txt").read_text(), "ok")


class StateTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)

    def test_expired_tokens_stop_working(self):
        auth = WorkerAuth(self.root)
        token_id, secret, _ = auth.issue("short", token_days=0.5 / 86400)
        self.assertEqual(auth.authenticate(secret), token_id)
        time.sleep(0.6)
        self.assertIsNone(auth.authenticate(secret))
        self.assertTrue(auth.exists(token_id))

    def test_labels_cannot_carry_terminal_escapes(self):
        auth = WorkerAuth(self.root)
        token_id, _, expires = auth.issue("a\x1b[2Jb\n", token_days=0)
        self.assertEqual(auth.list_tokens()[token_id]["label"], "a[2Jb")
        self.assertIsNone(expires)

    def test_a_failed_write_keeps_the_old_file_and_leaves_no_litter(self):
        path = self.root / "state.json"
        store.write_json(path, {"old": True})
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(store.json, "dump", side_effect=full):
            with self.assertRaises(OSError):
                store.write_json(path, {"new": True})
        self.assertEqual(store.read_json(path, None), {"old": True})
        self.assertEqual([p.name for p in self.root.iterdir()], ["state.json"])

    def test_job_cancelled_during_upload_never_runs(self):
        jobs = JobManager(self.root / "jobs", self.root / "cache")
        self.addCleanup(jobs.shutdown)
        job = jobs.create("t", ["true"], {}, None, False)
        jobs.cancel(job)
        jobs.enqueue(job)
        time.sleep(0.5)
        self.assertEqual(job["state"], "cancelled")

    def test_unfinished_jobs_are_lost_after_a_restart(self):
        first = JobManager(self.root / "jobs", self.root / "cache")
        job = first.create("t", ["true"], {}, None, False)
        first.shutdown()
        second = JobManager(self.root / "jobs", self.root / "cache")
        self.addCleanup(second.shutdown)
        self.assertEqual(second.get(job["id"], "t")["state"], "lost")

    def test_gpu_report(self):
        fake = self.root / "nvidia-smi"
        fake.write_text("#!/bin/sh\necho 'NVIDIA RTX 4060, 8188, 7900, 3'\n")
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{self.root}:{os.environ['PATH']}"}):
            found = system.gpus()
        self.assertEqual(found, [{
            "name": "NVIDIA RTX 4060", "memory_total_mb": "8188",
            "memory_free_mb": "7900", "busy_percent": "3",
        }])


class WorkerStartupTests(unittest.TestCase):
    def test_startup_does_not_wait_for_a_name_lookup(self):
        # http.server looks up the host name by default, which takes about 35 s on some Macs.
        directory = temporary_directory(self)
        with mock.patch("socket.getfqdn", side_effect=AssertionError("looked up a host name")):
            server = WorkerServer(("127.0.0.1", 0), directory)
        self.addCleanup(server.server_close)
        self.addCleanup(server.jobs.shutdown)
        self.assertEqual(server.server_port, server.server_address[1])


class ServerRobustnessTests(unittest.TestCase):
    def setUp(self):
        root = temporary_directory(self)
        self.project = root / "project"
        self.project.mkdir()
        (root / "server").mkdir()
        self.server = WorkerServer(("127.0.0.1", 0), root / "server", max_upload_mb=1)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def token(self) -> str:
        return pair("127.0.0.1", self.port, self.server.auth.create_code(), "test")[0]

    def state_of(self, job_id: str, wanted: set) -> str:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = self.server.jobs.jobs[job_id]["state"]
            if state in wanted:
                return state
            time.sleep(0.05)
        self.fail(f"job stayed {self.server.jobs.jobs[job_id]['state']}")

    def test_revoking_stops_a_running_job(self):
        worker = Worker(self.token())
        job = worker.submit(self.project, ["sleep", "60"]).job
        self.state_of(job["id"], {"running"})
        for token_id in list(self.server.auth.list_tokens()):
            self.server.auth.revoke(token_id)
        self.assertEqual(self.state_of(job["id"], FINISHED), "cancelled")

    def test_jobs_queue_for_a_free_slot(self):
        worker = Worker(self.token())
        first = worker.submit(self.project, ["sleep", "1"]).job
        second = worker.submit(self.project, ["true"]).job
        self.state_of(first["id"], {"running"})
        self.assertEqual(self.server.jobs.jobs[second["id"]]["state"], "queued")
        self.assertEqual(self.state_of(second["id"], FINISHED), "succeeded")

    def test_queue_survives_an_unexpected_error(self):
        worker = Worker(self.token())
        with mock.patch.object(self.server.jobs, "_command", side_effect=RuntimeError("boom")):
            broken = worker.submit(self.project, ["true"]).job
            self.assertEqual(self.state_of(broken["id"], FINISHED), "failed")
        fine = worker.submit(self.project, ["true"]).job
        self.assertEqual(self.state_of(fine["id"], FINISHED), "succeeded")

    def test_upload_limit(self):
        (self.project / "data").write_bytes(os.urandom(2 << 20))
        with self.assertRaisesRegex(RunthereError, "over the worker's"):
            Worker(self.token()).submit(self.project, ["true"])

    def test_upload_limit_counts_unpacked_bytes(self):
        (self.project / "zeros").write_bytes(bytes(2 << 20))  # a few KB compressed
        with self.assertRaisesRegex(RunthereError, "over the worker's"):
            Worker(self.token()).submit(self.project, ["true"])

    def test_address_override(self):
        details = security.decode_token(self.token())
        elsewhere = security.encode_token(
            "192.0.2.1", 1, details["fingerprint"], details["secret"])
        self.assertTrue(Worker(elsewhere, f"127.0.0.1:{self.port}").status()["hostname"])

    def test_silent_connections_are_dropped(self):
        with mock.patch.object(server_module, "UNAUTHENTICATED_SECONDS", 1):
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as idle:
                started = time.monotonic()
                self.assertEqual(idle.recv(1), b"")
        self.assertLess(time.monotonic() - started, 5)

    def wait_until(self, condition) -> None:
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, "the server never got there")
            time.sleep(0.01)

    def take_places(self, count: int) -> None:
        for _ in range(count):  # waits for the requests that are ending
            self.assertTrue(self.server.connections.acquire(timeout=10))

    def connect(self, count: int) -> list:
        """Connections that say nothing, in the order the server took them."""
        held = []
        for number in range(1, count + 1):
            held.append(socket.create_connection(("127.0.0.1", self.port), timeout=10))
            self.addCleanup(held[-1].close)
            self.wait_until(lambda: len(self.server.waiting) == number)
        return held

    def test_silent_connections_do_not_keep_a_paired_client_out(self):
        worker = Worker(self.token())
        self.take_places(server_module.MAX_CONNECTIONS)
        for _ in range(server_module.MAX_CONNECTIONS):
            self.server.connections.release()
        held = self.connect(server_module.MAX_CONNECTIONS)
        self.assertTrue(worker.status()["hostname"])
        self.assertEqual(held[0].recv(1), b"")  # the oldest made room
        held[1].settimeout(0.2)
        with self.assertRaises(socket.timeout):  # and only that one
            held[1].recv(1)

    def test_a_connection_with_a_valid_token_is_never_cut_to_make_room(self):
        token = self.token()
        self.take_places(server_module.MAX_CONNECTIONS)
        self.server.connections.release()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        secret = security.decode_token(token)["secret"]
        with context.wrap_socket(
                socket.create_connection(("127.0.0.1", self.port), timeout=10)) as busy:
            busy.sendall(f"POST /v1/echo HTTP/1.1\r\nAuthorization: Bearer {secret}\r\n"
                         "Content-Length: 2\r\n\r\n".encode())
            self.wait_until(lambda: self.server.live)
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as late:
                self.assertEqual(late.recv(1), b"")  # refused: nothing may make room
            busy.sendall(b"ok")
            self.assertIn(b" 200 ", busy.recv(1024))

    def test_the_address_with_the_most_silent_connections_makes_room(self):
        ends = {}
        for name, address in (("first", "192.0.2.1"), ("second", "192.0.2.2"),
                              ("third", "192.0.2.2")):
            ours, ends[name] = socket.socketpair()
            for end in (ours, ends[name]):
                end.settimeout(10)
                self.addCleanup(end.close)
            self.server.waiting[ours] = address
        self.assertTrue(self.server._make_room())
        self.assertEqual(ends["second"].recv(1), b"")  # the oldest of the busiest address
        self.assertEqual(sorted(self.server.waiting.values()), ["192.0.2.1", "192.0.2.2"])
        self.assertTrue(self.server._make_room())
        self.assertEqual(ends["first"].recv(1), b"")  # a tie: the oldest of all
        self.assertTrue(self.server._make_room())
        self.assertFalse(self.server._make_room())


if __name__ == "__main__":
    unittest.main()
