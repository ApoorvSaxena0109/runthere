import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from test_results import FakeWorker

from runthere import RunthereError, download, manifest, results, security
from runthere.client import Worker, pair
from runthere.jobs import FINISHED
from runthere.server import WorkerServer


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


class ResultFileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_secrets_and_links_are_not_uploaded(self):
        source = self.root / "source"
        source.mkdir()
        for name in ("main.py", ".env", "server.pem", "data.csv"):
            (source / name).write_text("x")
        (source / ".runthereignore").write_text("data.csv\n")
        (source / "link").symlink_to("/etc/hostname")
        files, _, skipped = manifest.scan(source)
        self.assertEqual([entry[0] for entry in files], [".runthereignore", "main.py"])
        self.assertEqual(skipped, ["link"])

    def job(self) -> Path:
        """A job folder that was given no files; returns its work folder."""
        (self.root / "job" / "work").mkdir(parents=True)
        (self.root / "job" / results.RECORD).write_text("[]")
        return self.root / "job" / "work"

    def listed(self, *paths) -> tuple[list, list]:
        reply = results.describe(self.root / "job", {"paths": list(paths)})
        return [entry["path"] for entry in reply["files"]], reply["unmatched"]

    def test_hostile_downloads_are_rejected(self):
        out = self.root / "out"
        out.mkdir()
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")}):
            for path in ("../escape", "/absolute"):
                with self.assertRaises(RunthereError):
                    download.download(FakeWorker({path: b"x"}), "0" * 12, out, changed=True)
            (out / "link").symlink_to("/etc")
            report = download.download(FakeWorker({"link/passwd": b"x"}), "0" * 12, out,
                                       paths=["link"])
        self.assertEqual((report.written, len(report.conflicts)), ([], 1))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["out"])

    def test_result_cannot_follow_a_link_out_of_the_job(self):
        work = self.job()
        (work / "sneaky").symlink_to("/etc")
        self.assertEqual(self.listed("sneaky/hostname"), ([], ["sneaky/hostname"]))
        with self.assertRaises(OSError):
            results.send(self.root / "job", "sneaky/hostname", 0, self.fail, None)

    def test_links_and_fifos_in_a_result_folder_are_left_out(self):
        work = self.job()
        (work / "out").mkdir()
        (work / "out" / "data").write_text("result")
        (work / "out" / "file-link").symlink_to("/etc/hostname")
        (work / "out" / "folder-link").symlink_to("/etc")
        os.mkfifo(work / "out" / "pipe")
        self.assertEqual(self.listed("out"), (["out/data"], []))
        self.assertEqual(self.listed("out/pipe"), ([], ["out/pipe"]))
        with self.assertRaises(RunthereError):
            results.send(self.root / "job", "out/pipe", 0, self.fail, None)

    def test_a_folder_swapped_for_a_link_while_listing_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "data").write_text("private")
        work = self.job()
        (work / "out" / "sub").mkdir(parents=True)
        (work / "out" / "sub" / "data").write_text("result")
        entry = results._entry

        def swapping(top, path):
            if path == "out/sub/data":  # listed, not yet read
                shutil.rmtree(work / "out" / "sub")
                os.symlink(outside, work / "out" / "sub")
            return entry(top, path)

        with mock.patch.object(results, "_entry", swapping):
            self.assertEqual(self.listed("out")[0], [])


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
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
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
        job = worker.submit(self.project, ["sh", "double.sh", "21"]).job
        self.assertEqual(self.wait(worker, job["id"])["state"], "succeeded")
        self.assertEqual(worker.read_log(job["id"], 0)[0], b"start\n")
        worker.pull(job["id"], "result.txt", self.project)
        self.assertEqual((self.project / "result.txt").read_text(), "42\n")

    def test_failure_timeout_and_cancel(self):
        worker = Worker(self.paired())
        failed = worker.submit(self.project, ["sh", "-c", "exit 3"]).job
        self.assertEqual(self.wait(worker, failed["id"])["exit_code"], 3)
        missing = worker.submit(self.project, ["no-such-program"]).job
        self.assertEqual(self.wait(worker, missing["id"])["exit_code"], 127)
        slow = worker.submit(self.project, ["sleep", "30"], timeout=1).job
        self.assertEqual(self.wait(worker, slow["id"])["state"], "timeout")

        long = worker.submit(self.project, ["sleep", "30"]).job
        self.wait(worker, long["id"], states={"running"})
        with self.assertRaisesRegex(RunthereError, "busy"):
            worker.submit(self.project, ["true"], no_queue=True)
        worker.cancel(long["id"])
        self.assertEqual(self.wait(worker, long["id"])["state"], "cancelled")

    def test_jobs_do_not_inherit_secrets(self):
        os.environ["RUNTHERE_TEST_SECRET"] = "leaked"
        self.addCleanup(os.environ.pop, "RUNTHERE_TEST_SECRET")
        worker = Worker(self.paired())
        job = worker.submit(
            self.project, ["sh", "-c", 'echo "$RUNTHERE_TEST_SECRET-$GIVEN"'], env={"GIVEN": "ok"}
        ).job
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
        job = first.submit(self.project, ["true"]).job
        self.wait(first, job["id"])
        self.assertEqual(second.jobs(), [])
        with self.assertRaisesRegex(RunthereError, "not found"):
            second.job(job["id"])


if __name__ == "__main__":
    unittest.main()
