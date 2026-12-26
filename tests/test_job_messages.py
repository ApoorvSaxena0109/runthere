"""What is said about a job that could not start, was lost, or was stopped with the worker."""

import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import jobs, workspace
from runthere.jobs import JobManager


class Case(WorkerCase):
    def setUp(self):
        super().setUp()
        self.client = self.worker()

    def script(self, name, data):
        path = self.project / name
        path.write_bytes(data)
        path.chmod(0o755)

    def output(self, job_id) -> str:
        return (self.server.jobs.directory(job_id) / "output.log").read_text()

    def said(self, command, **options) -> str:
        job = self.client.submit(self.project, command, **options).job
        job = self.wait(self.client, job["id"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 127))
        return self.output(job["id"])


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class NotStartedTests(Case):
    def test_a_missing_interpreter_is_named(self):
        self.script("tool", b"#!/nonexistent/python3 -u\nprint(1)\n")
        said = self.said(["./tool"])
        self.assertIn("'./tool' is there, but could not start", said)
        self.assertIn("interpreter '/nonexistent/python3', which is not on the worker", said)
        self.assertNotIn("'./tool' was not found", said)

    def test_windows_line_endings_are_mentioned(self):
        self.script("build.sh", b"#!/bin/sh\r\necho hi\r\n")
        said = self.said(["./build.sh"])
        self.assertIn("interpreter '/bin/sh'", said)
        self.assertIn("Windows line ending (CR LF)", said)

    def test_the_same_in_a_workspace(self):
        self.script("tool", b"#!/nonexistent/sh\n")
        self.assertIn("'./tool' is there", self.said(["./tool"], keep_workspace=True))

    def test_a_program_that_is_not_executable_is_named(self):
        self.script("tool", b"#!/bin/sh\n")
        (self.project / "tool").chmod(0o644)
        self.assertIn("'./tool' is there but is not executable (try: chmod +x)",
                      self.said(["./tool"]))

    def test_a_program_that_is_missing_is_still_not_found(self):
        self.assertIn("'./absent' was not found on the worker", self.said(["./absent"]))


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class DockerMessageTests(Case):
    """With a stand-in for the docker command."""

    def docker(self, script: str) -> str:
        path = self.root / "docker"
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)
        return str(path)

    def test_a_program_that_the_image_does_not_have_is_named(self):
        self.server.jobs.docker = self.docker(
            'case "$1" in run) echo "[FATAL tini (7)] exec make failed: No such file or '
            'directory"; exit 127;; esac')
        self.server.jobs.docker_image = "img"
        self.assertIn("'make' was not found on the worker: the Docker image", self.said(["make"]))

    def test_a_hung_docker_stop_warns_and_still_terminates_job_processes(self):
        self.server.jobs.docker = self.docker("sleep 5")
        self.server.jobs.docker_image = "img"
        process = type("Process", (), {"pid": 123, "poll": lambda self: 0})()
        job = {"id": "a" * 32, "token_id": "test"}
        warning = io.StringIO()
        with mock.patch.object(jobs, "DOCKER_CLEANUP_SECONDS", 0.1), \
             mock.patch.object(jobs.processes, "of_job", return_value=[]), \
             mock.patch.object(jobs.processes, "send") as send, \
             redirect_stderr(warning):
            self.server.jobs._terminate(job, process)

        send.assert_called_once()
        self.assertIn("Docker stop cleanup did not finish; continuing", warning.getvalue())

    def test_a_job_that_exits_127_by_itself_gets_no_such_line(self):
        self.server.jobs.docker = self.docker('case "$1" in run) exit 127;; esac')
        self.server.jobs.docker_image = "img"
        self.assertNotIn("not found", self.said(["sh", "-c", "exit 127"]))

    def test_serve_warns_of_what_will_fail_every_job(self):
        absent = self.docker('echo "Error response from daemon: No such image: x" >&2; exit 1')
        with mock.patch.object(jobs.shutil, "which", return_value=None):
            notes = jobs.docker_notes(absent, "x", True)
        self.assertEqual(len(notes), 2, notes)
        self.assertIn("the image x is not on this machine", notes[0])
        self.assertIn("nvidia-smi", notes[1])
        down = self.docker('echo "Cannot connect to the Docker daemon" >&2; exit 1')
        self.assertIn("Cannot connect", jobs.docker_notes(down, "x", False)[0])
        no_socket = self.docker('echo "failed to connect to the docker API: dial unix /x.sock: '
                                'connect: no such file or directory" >&2; exit 1')
        self.assertIn("docker cannot be asked", jobs.docker_notes(no_socket, "x", False)[0])
        self.assertEqual(jobs.docker_notes(self.docker("echo sha256:1"), "x", False), [])


class TokenTests(Case):
    server_options = {"slots": 1}

    def test_a_job_cancelled_with_its_token_says_so(self):
        running = self.client.submit(self.project, ["sleep", "30"]).job["id"]
        self.wait(self.client, running, states=("running",))
        waiting = self.client.submit(self.project, ["true"]).job["id"]
        jobs = self.server.jobs
        self.server.auth.revoke(jobs.jobs[waiting]["token_id"])
        jobs.cancel_inactive()
        deadline = time.monotonic() + 20
        while jobs.jobs[running]["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("expired or was revoked", self.output(waiting))
        self.assertIn("cancelled because its token was revoked", self.output(running))


class LostTests(unittest.TestCase):
    def test_a_job_lost_to_a_restart_says_so_in_its_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ids = {"a" * 12: ("queued", None), "b" * 12: ("running", time.time())}
            for job_id, (state, started) in ids.items():
                folder = root / "server" / "jobs" / job_id
                folder.mkdir(parents=True)
                (folder / "output.log").write_text("")
                (folder / "job.json").write_text(json.dumps({
                    "id": job_id, "token_id": "t", "command": ["true"], "state": state,
                    "created": time.time(), "started": started, "finished": None,
                    "exit_code": None, "timeout": None}))
            jobs = JobManager(root / "server" / "jobs", root / "server" / "cache")
            jobs.shutdown()
            for job_id, ending in (("a" * 12, "it never started"), ("b" * 12, "it had started")):
                self.assertEqual(jobs.jobs[job_id]["state"], "lost")
                self.assertEqual(
                    (jobs.directory(job_id) / "output.log").read_text(),
                    f"runthere: the worker stopped or restarted before this job finished; "
                    f"{ending}\n")


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class FinishedRecordTests(Case):
    def test_a_final_record_write_failure_keeps_the_result_after_restart(self):
        real_write = jobs.write_json

        def fail_finished(path, value):
            if path.name == "job.json" and value.get("state") in {
                    "succeeded", "failed", "cancelled", "timeout"}:
                raise PermissionError("the job record is read-only")
            return real_write(path, value)

        with mock.patch.object(jobs, "write_json", side_effect=fail_finished):
            job_id = self.client.submit(
                self.project, ["sh", "-c", "echo work done; exit 7"]).job["id"]
            result = self.wait(self.client, job_id)
            self.assertEqual((result["state"], result["exit_code"]), ("failed", 7))
            self.assertIn("could not save its record", self.output(job_id))
            self.assertNotIn("could not run the job", self.output(job_id))

            self.server.jobs.shutdown()
            reloaded = JobManager(self.server.jobs.root, self.server.jobs.cache_root)
            self.addCleanup(reloaded.shutdown)
            recovered = reloaded.jobs[job_id]
            self.assertEqual((recovered["state"], recovered["exit_code"]), ("failed", 7))


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class StopTests(Case):
    def test_a_client_that_waits_gets_the_final_state_when_the_worker_stops(self):
        script = ("trap 'echo bye; sleep 1; exit 1' TERM; echo up; "
                  "while :; do sleep 0.1; done")
        job_id = self.client.submit(self.project, ["sh", "-c", script]).job["id"]
        until = time.monotonic() + 20
        while self.output(job_id) != "up\n" and time.monotonic() < until:
            time.sleep(0.05)
        replies = []
        waiting = threading.Thread(
            target=lambda: replies.append(self.client.read_log(job_id, 3, 20)))
        waiting.start()
        time.sleep(1)  # let the request reach the worker and wait there
        self.server.shutdown()
        self.server.server_close()
        # The reply is out by the time the worker would exit.
        self.assertEqual(self.server.live, {})
        waiting.join(10)
        data, _, state, _ = replies[0]
        self.assertEqual(state, "cancelled")
        self.assertIn(b"bye", data)
        self.assertIn(b"cancelled because the worker was stopped", data)


if __name__ == "__main__":
    unittest.main()
