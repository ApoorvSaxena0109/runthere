"""`worker clean` and `worker reset`: what goes, what stays, and nothing without a yes."""

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_owner
from test_owner import invoke, isolate, record, serve_lock

from runthere import RunthereError, cleanup, owner, store
from runthere.auth import WorkerAuth


def answer(text):
    """A person at a terminal who types `text`."""
    return mock.patch.multiple(cleanup, _interactive=lambda: True, _ask=lambda prompt: text)


def put(path, data=b"x" * 5000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        self.done = record(self.directory, "a" * 12, state="succeeded", finished=1.0)
        self.left = record(self.directory, "b" * 12, state="running")  # no process is alive
        put(self.done / "work" / "out.bin")
        (self.done / "work" / "locked").mkdir()
        put(self.done / "work" / "locked" / "f")
        os.chmod(self.done / "work" / "locked", 0o500)
        self.addCleanup(self.unlock)
        self.cache = put(self.directory / "cache" / "abcd1234" / "lib").parent
        self.blob = put(self.directory / "blobs" / "abcd1234" / "ff" / ("f" * 64))
        WorkerAuth(self.directory).issue("laptop")

    def unlock(self):
        if (self.done / "work" / "locked").exists():
            os.chmod(self.done / "work" / "locked", 0o700)

    def everything(self):
        return [self.done, self.left, self.cache, self.blob]

    def test_nothing_is_deleted_without_a_yes(self):
        for verb in ("clean", "reset"):
            code, _, err = invoke(verb)  # stdin is not a terminal
            self.assertEqual(code, 125, err)
            self.assertIn("needs a person to agree", err)
            with answer("y"):  # only the whole word
                code, _, err = invoke(verb)
            self.assertEqual(code, 125, err)
            self.assertIn("Nothing was deleted", err)
        self.assertTrue(all(path.exists() for path in self.everything()))
        self.assertEqual(len(WorkerAuth(self.directory).list_tokens()), 1)
        self.assertFalse((self.directory / "cert.pem").exists())

    def test_neither_runs_inside_a_job(self):
        with mock.patch.dict(os.environ, {"RUNTHERE_JOB_ID": "a" * 12}):
            for verb in ("clean", "reset"):
                code, _, err = invoke(verb, "--yes")
                self.assertEqual(code, 125, err)
        self.assertTrue(all(path.exists() for path in self.everything()))

    def test_clean_shows_sizes_and_keeps_tokens(self):
        with answer("yes"):
            code, _, err = invoke("clean")
        self.assertEqual(code, 0, err)
        for text in ("2 finished jobs", "1 job cache", "1 uploaded file", "Freed"):
            self.assertIn(text, err)
        self.assertFalse(any(path.exists() for path in self.everything()))
        self.assertEqual(len(WorkerAuth(self.directory).list_tokens()), 1)
        code, _, err = invoke("clean")
        self.assertEqual((code, err.strip()), (0, "Nothing to clean."))

    def test_clean_can_keep_the_cache(self):
        code, _, err = invoke("clean", "--yes", "--keep-cache")
        self.assertEqual(code, 0, err)
        self.assertTrue(self.cache.exists())
        self.assertFalse(self.done.exists())

    def test_a_link_in_a_job_is_not_followed(self):
        outside = put(self.root / "outside" / "keep")
        (self.done / "work" / "link").symlink_to(outside.parent)
        (self.directory / "cache" / "linked").symlink_to(outside.parent)
        code, _, err = invoke("clean", "--yes")
        self.assertEqual(code, 0, err)
        self.assertTrue(outside.exists())

    def test_reset_forgets_everyone(self):
        auth = WorkerAuth(self.directory)
        auth.create_code()
        owner.Control(self.directory).pause()
        code, _, err = invoke("reset", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(auth.list_tokens(), {})
        self.assertFalse(auth.pairing_path.exists())
        self.assertFalse(any(path.exists() for path in self.everything()))
        self.assertIsNotNone(owner.Control(self.directory).paused())
        self.assertIn("reset", [e["event"] for e in owner.Control(self.directory).read_log(9)[0]])
        first = (self.directory / "cert.pem").read_bytes()
        with mock.patch.object(owner, "service_file", return_value=Path("runthere.service")):
            self.assertIn("background service again", invoke("reset", "--yes")[2])
        self.assertNotEqual((self.directory / "cert.pem").read_bytes(), first)

    def test_reset_counts_the_jobs_it_would_cancel_in_good_english(self):
        with mock.patch.object(owner.Control, "is_serving", return_value=True):
            self.assertIn("cancel 1 job that is running or queued", invoke("reset")[2])
            record(self.directory, "c" * 12, state="queued")
            self.assertIn("cancel 2 jobs that are running or queued", invoke("reset")[2])

    def test_clean_does_not_start_beside_a_worker(self):
        with serve_lock(self.directory):
            with self.assertRaises(RunthereError):
                cleanup._lock(self.directory)


class ServingTests(test_owner.Live):
    def finished(self, client) -> str:
        job_id = self.start(client, ["sh", "-c", "echo hi > \"$RUNTHERE_CACHE/c\""], "succeeded")
        self.until(lambda: self.server.jobs.directory(job_id).joinpath("job.json").exists())
        return job_id

    def test_clean_leaves_running_jobs_and_their_cache(self):
        busy, idle = self.worker(), self.worker()
        old = self.finished(idle)
        mine = self.finished(busy)
        running = self.start(busy)
        with answer("yes"):
            code, _, err = invoke("clean")
        self.assertEqual(code, 0, err)
        self.assertIn("Left alone: 1 job", err)
        self.until(lambda: old not in self.server.jobs.jobs and mine not in self.server.jobs.jobs)
        self.assertEqual(self.state(running), "running")
        self.assertEqual(len(list((self.directory / "cache").iterdir())), 1)
        self.assertIsNone(self.control.paused())
        self.control.request_cancel(running)
        self.until(lambda: self.state(running) == "cancelled")
        self.finished(busy)  # and it takes work again

    def test_clean_removes_a_damaged_finished_job_while_serving(self):
        client = self.worker()
        job_id = self.finished(client)
        record = self.server.jobs.directory(job_id) / "job.json"
        record.write_text("garbage")

        code, _, err = invoke("clean", "--yes")

        self.assertEqual(code, 0, err)
        self.assertIn("1 damaged job (record cannot be read)", err)
        self.assertIn(job_id, err)
        self.assertFalse(record.parent.exists())

    def test_clean_keeps_a_damaged_record_for_a_live_job(self):
        client = self.worker()
        job_id = self.start(client)
        record = self.server.jobs.directory(job_id) / "job.json"
        record.write_text("garbage")

        code, _, err = invoke("clean", "--yes")

        self.assertEqual(code, 0, err)
        self.assertIn("Left alone: 1 job still running or queued", err)
        self.assertTrue(record.parent.exists())
        self.control.request_cancel(job_id)
        self.until(lambda: self.state(job_id) == "cancelled")

    def test_clean_keeps_a_damaged_record_if_the_server_keeps_no_markers(self):
        client = self.worker()
        job_id = self.start(client)
        record = self.server.jobs.directory(job_id) / "job.json"
        record.write_text("garbage")
        # What an older `serve` that is still running after an upgrade leaves behind.
        (self.control.active_jobs_path / job_id).unlink()
        (self.control.active_jobs_path / "server").unlink()

        code, _, err = invoke("clean", "--yes")

        self.assertEqual(code, 0, err)
        self.assertIn("Left alone: 1 job still running or queued", err)
        self.assertTrue(record.parent.exists())
        self.control.request_cancel(job_id)
        self.until(lambda: self.state(job_id) == "cancelled")

    def test_clean_leaves_the_workspace_a_waiting_job_will_use(self):
        client = self.worker()
        _, reply = self.submit(client, ["sh", "-c", "touch made"], workspace="a" * 32)
        first = reply["job"]["id"]
        self.until(lambda: self.state(first) == "succeeded")
        busy = self.start(client)  # takes the only slot
        _, reply = self.submit(client, ["ls", "made"], workspace="a" * 32)
        second = reply["job"]["id"]
        code, _, err = invoke("clean", "--yes")
        self.assertEqual(code, 0, err)
        self.control.request_cancel(busy)
        self.until(lambda: self.state(second) in ("succeeded", "failed"))
        self.assertEqual(self.state(second), "succeeded")

    def test_clean_frees_the_upload_quota(self):
        client = self.worker()
        data = b"y" * 5000
        status, reply = self.submit(client, ["true"])
        status, reply = self.post(client, "/v1/blobs", test_owner.frames(data))
        self.assertEqual(status, 200, reply)
        key = self.server.auth.store_of(next(iter(self.server.auth.list_tokens())))
        before = self.server.blobs._used[key]
        code, _, err = invoke("clean", "--yes")
        self.assertEqual(code, 0, err)
        self.until(lambda: self.server.blobs._used[key] < before)

    def test_an_owners_pause_outlasts_clean(self):
        client = self.worker()
        self.finished(client)
        self.control.pause()
        code, _, err = invoke("clean", "--yes")
        self.assertEqual(code, 0, err)
        self.assertIsNotNone(self.control.paused())

    def test_a_pause_asked_for_during_clean_stays(self):
        self.assertTrue(self.control.pause_for_cleaning())
        self.control.pause()  # the owner, from another terminal
        self.control.resume_after_cleaning()
        self.assertIsNotNone(self.control.paused())

    def test_reset_cancels_stops_and_revokes(self):
        client = self.worker()
        running = self.start(client)
        code, _, err = invoke("reset", "--yes")
        self.assertEqual(code, 0, err)
        self.assertIn("cancel 1 job", err)
        self.assertFalse(self.control.is_serving())
        self.assertEqual(self.server.auth.list_tokens(), {})
        self.assertFalse(self.server.jobs.directory(running).exists())
        with self.assertRaises(RunthereError):
            client.job(running)


class DockerLeftoverTests(unittest.TestCase):
    """Docker that does not answer must not stop `worker reset` from revoking access."""

    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        record(self.directory, "b" * 12, state="running")  # no process is alive
        WorkerAuth(self.directory).issue("laptop")

    def fake_docker(self, script):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "docker"
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        patch = mock.patch.object(cleanup, "find_docker", return_value=str(path))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_docker_that_does_not_answer_is_given_up_on(self):
        self.fake_docker("exec sleep 30\n")
        with mock.patch.object(cleanup, "DOCKER_CLEANUP_SECONDS", 0.5):
            began = time.monotonic()
            cleanup._stop_leftovers(owner._control())
        self.assertLess(time.monotonic() - began, 5)

    def test_a_docker_that_is_gone_is_not_an_error(self):
        with mock.patch.object(cleanup, "find_docker", return_value="/nonexistent/docker"):
            cleanup._stop_leftovers(owner._control())

    def test_reset_revokes_even_if_docker_hangs(self):
        self.fake_docker("exec sleep 30\n")
        with mock.patch.object(cleanup, "DOCKER_CLEANUP_SECONDS", 0.5):
            code, _, err = invoke("reset", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(WorkerAuth(self.directory).list_tokens(), {})

    def test_reset_revokes_before_it_waits_for_docker(self):
        seen = []

        def stop(control):
            seen.append(dict(WorkerAuth(self.directory).list_tokens()))

        with mock.patch.object(cleanup, "_stop_leftovers", stop):
            code, _, err = invoke("reset", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, [{}])


if __name__ == "__main__":
    unittest.main()
