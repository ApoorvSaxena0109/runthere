import io
import os
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path

from runthere import RunthereError, archive, security
from runthere.client import Worker, pair
from runthere.jobs import FINISHED
from runthere.server import WorkerServer


def tar_with(member: tarfile.TarInfo, data: bytes = b"") -> io.BytesIO:
    bundle = io.BytesIO()
    with tarfile.open(fileobj=bundle, mode="w:gz") as tar:
        tar.addfile(member, io.BytesIO(data))
    bundle.seek(0)
    return bundle


class SecurityTests(unittest.TestCase):
    def test_token_round_trip(self):
        token = security.encode_token("10.0.0.2", 7722, "ab" * 32, "secret")
        self.assertEqual(security.decode_token(token)["host"], "10.0.0.2")
        with self.assertRaises(RunthereError):
            security.decode_token("rt_nonsense")

    def test_proof_is_bound_to_certificate(self):
        one = security.pairing_proof("client", "ABCD-2345", "aa", "00")
        self.assertEqual(one, security.pairing_proof("client", "abcd2345", "aa", "00"))
        self.assertNotEqual(one, security.pairing_proof("client", "ABCD-2345", "bb", "00"))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_secrets_and_links_are_not_packed(self):
        source = self.root / "source"
        source.mkdir()
        for name in ("main.py", ".env", "server.pem", "data.csv"):
            (source / name).write_text("x")
        (source / ".runthereignore").write_text("data.csv\n")
        (source / "link").symlink_to("/etc/hostname")
        bundle = io.BytesIO()
        skipped = archive.pack_project(source, bundle)
        bundle.seek(0)
        written = archive.extract(bundle, self.root / "out")
        self.assertEqual(sorted(written), [".runthereignore", "main.py"])
        self.assertEqual(skipped, ["link"])

    def test_hostile_archives_are_rejected(self):
        escape = tarfile.TarInfo("../escape")
        link = tarfile.TarInfo("link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        for member in (escape, tarfile.TarInfo("/absolute"), link):
            with self.assertRaises(RunthereError):
                archive.extract(tar_with(member), self.root / "out")

    def test_result_cannot_follow_a_link_out_of_the_job(self):
        work = self.root / "work"
        work.mkdir()
        (work / "sneaky").symlink_to("/etc")
        with self.assertRaises(RunthereError):
            archive.pack_path(work, "sneaky/hostname", io.BytesIO())


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        (self.project / "double.sh").write_text('echo "start"; echo $((2 * $1)) > result.txt\n')
        state = root / "server"
        state.mkdir()
        self.server = WorkerServer(("127.0.0.1", 0), state)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def paired(self) -> str:
        code = self.server.auth.create_code()
        token, _ = pair("127.0.0.1", self.port, code, "test")
        return token

    def wait(self, worker: Worker, job_id: str, states=FINISHED) -> dict:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = worker.job(job_id)
            if job["state"] in states:
                return job
            time.sleep(0.1)
        self.fail("job did not reach the expected state")

    def test_pair_run_and_download(self):
        worker = Worker(self.paired())
        job, _, _ = worker.submit(self.project, ["sh", "double.sh", "21"])
        self.assertEqual(self.wait(worker, job["id"])["state"], "succeeded")
        self.assertEqual(worker.read_log(job["id"], 0)[0], b"start\n")
        worker.pull(job["id"], "result.txt", self.project)
        self.assertEqual((self.project / "result.txt").read_text(), "42\n")

    def test_failure_timeout_and_cancel(self):
        worker = Worker(self.paired())
        failed, _, _ = worker.submit(self.project, ["sh", "-c", "exit 3"])
        self.assertEqual(self.wait(worker, failed["id"])["exit_code"], 3)
        missing, _, _ = worker.submit(self.project, ["no-such-program"])
        self.assertEqual(self.wait(worker, missing["id"])["exit_code"], 127)
        slow, _, _ = worker.submit(self.project, ["sleep", "30"], timeout=1)
        self.assertEqual(self.wait(worker, slow["id"])["state"], "timeout")

        long, _, _ = worker.submit(self.project, ["sleep", "30"])
        self.wait(worker, long["id"], states={"running"})
        with self.assertRaisesRegex(RunthereError, "busy"):
            worker.submit(self.project, ["true"], no_queue=True)
        worker.cancel(long["id"])
        self.assertEqual(self.wait(worker, long["id"])["state"], "cancelled")

    def test_jobs_do_not_inherit_secrets(self):
        os.environ["RUNTHERE_TEST_SECRET"] = "leaked"
        self.addCleanup(os.environ.pop, "RUNTHERE_TEST_SECRET")
        worker = Worker(self.paired())
        job, _, _ = worker.submit(
            self.project, ["sh", "-c", 'echo "$RUNTHERE_TEST_SECRET-$GIVEN"'], env={"GIVEN": "ok"}
        )
        self.wait(worker, job["id"])
        self.assertEqual(worker.read_log(job["id"], 0)[0], b"-ok\n")

    def test_codes_are_single_use_and_attempt_limited(self):
        code = self.server.auth.create_code()
        pair("127.0.0.1", self.port, code, "first")
        with self.assertRaisesRegex(RunthereError, "no active pairing code"):
            pair("127.0.0.1", self.port, code, "again")

        code = self.server.auth.create_code()
        for _ in range(4):
            with self.assertRaisesRegex(RunthereError, "wrong pairing code"):
                pair("127.0.0.1", self.port, "AAAA-AAAA", "guess")
        with self.assertRaisesRegex(RunthereError, "too many"):
            pair("127.0.0.1", self.port, "AAAA-AAAA", "guess")
        with self.assertRaises(RunthereError):
            pair("127.0.0.1", self.port, code, "late")

    def test_revoked_token_and_wrong_certificate(self):
        token = self.paired()
        details = security.decode_token(token)
        impostor = security.encode_token("127.0.0.1", self.port, "00" * 32, details["secret"])
        with self.assertRaisesRegex(RunthereError, "certificate does not match"):
            Worker(impostor).status()

        for token_id in self.server.auth.list_tokens():
            self.server.auth.revoke(token_id)
        with self.assertRaisesRegex(RunthereError, "revoked"):
            Worker(token).status()

    def test_one_token_cannot_see_another_tokens_jobs(self):
        first, second = Worker(self.paired()), Worker(self.paired())
        job, _, _ = first.submit(self.project, ["true"])
        self.wait(first, job["id"])
        self.assertEqual(second.jobs(), [])
        with self.assertRaisesRegex(RunthereError, "not found"):
            second.job(job["id"])


if __name__ == "__main__":
    unittest.main()
