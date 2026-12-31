"""The owner's view and controls. Loopback only, every file in a temporary directory."""

import contextlib
import fcntl
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase, frames, job_body, manifest_of

from runthere import RunthereError, cli, jobs as jobs_module, owner, processes, server, store
from runthere.auth import WorkerAuth

SLEEP = ["sleep", "30"]
ESCAPES = "\x1b[2J\x1b]0;title\x07\u202egpj.\x9b31m\x00\r\nend"


def isolate(case) -> Path:
    """A temporary HOME and RUNTHERE_HOME, and no job id inherited from outside."""
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    root = Path(temporary.name).resolve()
    patch = mock.patch.dict(os.environ, {
        "RUNTHERE_HOME": str(root / "home"), "HOME": str(root / "user"),
        "XDG_CONFIG_HOME": str(root / "user" / ".config"),
    })
    patch.start()
    case.addCleanup(patch.stop)
    os.environ.pop("RUNTHERE_JOB_ID", None)
    return root


def invoke(*argv):
    """`runthere worker ...` as typed: (code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["worker", *argv])
    return code, out.getvalue(), err.getvalue()


def record(directory: Path, job_id: str, **fields) -> Path:
    job = {"id": job_id, "token_id": "abcd1234", "command": ["make"], "state": "queued",
           "created": time.time() - 65, "started": None, "finished": None, "exit_code": None,
           "timeout": None, "project": "proj", **fields}
    folder = directory / "jobs" / job_id
    (folder / "work").mkdir(parents=True, exist_ok=True)
    store.write_json(folder / "job.json", job)
    return folder


@contextlib.contextmanager
def serve_lock(directory: Path):
    with open(directory / "serve.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def install_fake_service():
    """The files service.py writes, in the temporary HOME. No service manager is involved."""
    for platform in ("linux", "darwin"):
        user = Path(os.environ["HOME"])
        path = (user / "Library" / "LaunchAgents" / "runthere.worker.plist" if platform == "darwin"
                else user / ".config" / "systemd" / "user" / "runthere.service")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fake")


class Live(WorkerCase):
    """A real server that holds serve.lock the way `runthere serve` does."""

    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        self.control = owner.Control(self.directory)
        lock = open(self.directory / "serve.lock", "a")
        self.addCleanup(lock.close)
        self.assertTrue(owner.acquire_serve_lock(lock))
        self.control.clear_stop()
        self.server = server.WorkerServer(("127.0.0.1", 0), self.directory, max_upload_mb=8)
        self.control.mark_running("127.0.0.1", self.server.server_address[1])

        def serve():
            try:
                self.server.serve_forever(poll_interval=0.05)
            finally:
                self.server.server_close()
                self.control.clear_running()
                lock.close()

        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 30)
        self.addCleanup(self.server.shutdown)

    def submit(self, client, command, **fields):
        return self.post(client, "/v1/jobs", job_body(command=command, **fields))

    def start(self, client, command=SLEEP, state="running") -> str:
        status, reply = self.submit(client, command)
        self.assertEqual(status, 201, reply)
        job_id = reply["job"]["id"]
        # The owner's commands read the record on disk, which is written just after the
        # state in memory changes: wait for both.
        self.until(lambda: self.state(job_id) == state
                   and self.control.job_records().get(job_id, {}).get("state") == state)
        return job_id

    def state(self, job_id: str) -> str:
        return self.server.jobs.jobs[job_id]["state"]

    def until(self, condition):
        deadline = time.monotonic() + 15
        while not condition():
            self.assertLess(time.monotonic(), deadline, "condition never held")
            time.sleep(0.02)

    def events(self) -> list:
        return [(e["event"], e.get("job")) for e in self.control.read_log(500)[0]]


class LiveTests(Live):
    def test_status_keeps_job_name_separate_from_token_label(self):
        client = self.worker()
        status, result = self.submit(client, ["sleep", "30"], name="baseline")
        self.assertEqual(status, 201)
        self.wait(client, result["job"]["id"], states={"running"})
        report = json.loads(invoke("status", "--json")[1])["data"]
        job = report["jobs"][0]
        self.assertEqual((job["name"], job["label"]), ("baseline", "test"))
        self.assertIn("baseline", invoke("status")[1])

    def test_status_of_a_serving_worker(self):
        client = self.worker()
        job = self.start(client, ["sh", "-c", "sleep 30"])
        report = json.loads(invoke("status", "--json")[1])["data"]
        self.assertTrue(report["serving"])
        self.assertEqual(report["server"]["pid"], os.getpid())
        self.assertEqual(report["server"]["port"], self.server.server_address[1])
        self.assertEqual([(j["id"], j["state"], j["label"]) for j in report["jobs"]],
                         [(job, "running", "test")])
        self.assertNotIn("alive_pids", report["jobs"][0])
        envelope = json.loads(invoke("status", "--json")[1])
        self.assertEqual((envelope["command"], envelope["ok"], envelope["next"]),
                         ("worker", True, None))
        text = invoke("status")[1]
        self.assertIn("Serving   yes: PID", text)
        self.assertIn("sh -c 'sleep 30'", text)
        self.assertNotIn(client.secret, text + json.dumps(report))

    def test_pause_refuses_new_work_and_keeps_the_queued_job(self):
        client = self.worker()
        first = self.start(client)
        second = self.start(client, ["true"], state="queued")
        code, _, said = invoke("pause")
        self.assertEqual(code, 0)
        self.assertIn(f"still running ({first})", said)

        status, reply = self.submit(client, ["echo", "no"])
        self.assertEqual((status, reply), (503, {"error": owner.PAUSED_MESSAGE}))
        status, reply = self.post(client, "/v1/blobs", frames(b"data"))
        self.assertEqual((status, reply), (503, {"error": owner.PAUSED_MESSAGE}))
        self.assertEqual(self.stored(), [])
        status, reply = self.submit(client, ["cat", "f0"], files=manifest_of(b"data"),
                                    dry_run=True)
        self.assertEqual(status, 200)
        self.assertIn("missing", reply)
        status, reply = self.submit(client, SLEEP)  # the same as the unfinished job
        self.assertEqual((status, reply["job"]["id"]), (200, first))

        self.assertEqual(invoke("cancel", first)[0], 0)
        time.sleep(0.6)
        self.assertEqual(self.state(second), "queued")
        self.assertEqual(len(self.server.jobs.jobs), 2)

        self.assertEqual(invoke("resume")[0], 0)
        self.until(lambda: self.state(second) == "succeeded")
        self.assertEqual(self.submit(client, ["true"])[0], 201)

    def test_timed_pause_releases_pending_work(self):
        client = self.worker()
        first = self.start(client)
        second = self.start(client, ["true"], state="queued")
        code, _, said = invoke("pause", "--for", "2h")
        self.assertEqual(code, 0, said)
        report = json.loads(invoke("status", "--json")[1])["data"]["paused"]
        self.assertEqual(report["until"] - report["since"], 7200)
        self.assertIn("automatically resumes at", invoke("status")[1])
        self.assertEqual(self.submit(client, ["echo", "blocked"])[0], 503)
        self.assertEqual(invoke("cancel", first)[0], 0)

        store.write_json(self.control.pause_path, {"since": report["since"] - 7200,
                                                   "until": time.time() - 1})
        self.until(lambda: self.state(second) == "succeeded")
        self.assertEqual(self.submit(client, ["echo", "accepted"])[0], 201)

    def test_pause_now_cancels_what_runs_and_nothing_else(self):
        client = self.worker()
        first = self.start(client)
        second = self.start(client, ["true"], state="queued")
        code, _, said = invoke("pause", "--now")
        self.assertEqual(code, 0)
        self.assertIn(f"job {first}: cancelled", said)
        self.assertEqual((self.state(first), self.state(second)), ("cancelled", "queued"))

    def test_cancel_one_and_all(self):
        client = self.worker()
        first = self.start(client)
        second = self.start(client, ["sleep", "31"], state="queued")
        third = self.start(client, ["sleep", "32"], state="queued")
        code, _, said = invoke("cancel", second)
        self.assertEqual(code, 0)
        self.assertIn(f"Job {second}: cancelled", said)
        self.assertEqual(self.state(first), "running")
        code, _, said = invoke("cancel", "--all")
        self.assertEqual(code, 0, said)
        self.assertEqual({self.state(j) for j in (first, second, third)}, {"cancelled"})
        self.assertEqual(self.control.cancel_requests(), [])
        code, _, said = invoke("cancel", first)
        self.assertEqual(code, 0)
        self.assertIn("already finished: cancelled", said)
        self.assertNotIn("requested", said)
        self.assertIn(("cancel", first), self.events())

    def test_cancel_jobs_for_one_token_only(self):
        first_client = self.worker()
        other_client = self.worker()
        first_token = self.server.auth.authenticate(first_client.secret, renew=False)
        other_token = self.server.auth.authenticate(other_client.secret, renew=False)
        self.assertNotEqual(first_token, other_token)

        first_id = self.start(first_client)
        second, reply2 = self.submit(first_client, ["true"])
        self.assertEqual(second, 201)
        other, reply3 = self.submit(other_client, ["sleep", "30"])
        self.assertEqual(other, 201)
        second_id, other_id = reply2["job"]["id"], reply3["job"]["id"]

        code, _, said = invoke("cancel", "--token", first_token)
        self.assertEqual(code, 0, said)
        self.assertIn(f"Job {first_id}: cancelled", said)
        self.assertIn(f"Job {second_id}: cancelled", said)
        self.assertEqual(self.state(first_id), "cancelled")
        self.assertEqual(self.state(second_id), "cancelled")
        self.until(lambda: self.state(other_id) == "running")
        self.assertEqual(self.state(other_id), "running")
        self.assertTrue(self.server.auth.is_active(first_token))

        self.assertEqual(invoke("cancel", other_id)[0], 0)
        status, reply = self.submit(first_client, ["true"])
        self.assertEqual(status, 201, reply)
        self.until(lambda: self.state(reply["job"]["id"]) == "succeeded")

    def test_cancel_with_an_unknown_token_fails(self):
        code, _, said = invoke("cancel", "--token", "ffffffffffff")
        self.assertEqual(code, 125)
        self.assertIn("no token with ID ffffffffffff", said)

    def test_cancel_token_requires_a_single_selection(self):
        token_id = next(iter(self.server.auth.list_tokens()), "abcd1234")
        self.assertEqual(invoke("cancel", "--token", token_id, "--all")[0], 125)
        self.assertEqual(invoke("cancel", "aaaaaaaaaaaa", "--token", token_id)[0], 125)

    def test_stop_through_the_flag(self):
        client = self.worker()
        first = self.start(client)
        second = self.start(client, ["true"], state="queued")
        code, _, said = invoke("stop")
        self.assertEqual(code, 0, said)
        self.assertIn("The worker has stopped.", said)
        self.assertIn(f"job {first}: cancelled", said)
        self.assertIn(f"will not run: {second}", said)
        self.assertNotIn("service", said)
        self.assertFalse(self.control.is_serving())
        self.assertFalse(self.control.stop_requested())
        self.assertFalse(self.control.running_path.exists())

    def test_stop_mentions_the_background_service(self):
        install_fake_service()
        with mock.patch.object(owner, "lingering", return_value=False):
            code, _, said = invoke("stop")
        self.assertEqual(code, 0)
        self.assertIn("starts again at next login", said)
        self.assertIn("runthere service remove", said)

    def test_stop_does_not_promise_a_login_to_a_worker_that_lingers(self):
        install_fake_service()
        with mock.patch.object(owner, "lingering", return_value=True):
            _, _, said = invoke("stop")
            _, status, _ = invoke("status")
        self.assertNotIn("at next login", said)
        self.assertIn("starts at the next boot", said)
        self.assertIn("it starts again at boot", status)

    def test_opening_a_pairing_code_is_logged_without_the_code(self):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(["code"]), 0)
        code = store.read_json(self.server.auth.pairing_path, {})["code"]
        self.assertIn(code, said.getvalue())
        entries = self.control.read_log(100)[0]
        self.assertEqual([e["event"] for e in entries], ["code-open"])
        self.assertEqual(set(entries[0]), {"time", "event"})
        raw = self.control.log_path.read_text()
        self.assertNotIn(code, raw)
        self.assertNotIn(code.replace("-", ""), raw)
        self.assertIn("code-open", invoke("log")[1])

    def test_only_successful_client_removal_is_logged(self):
        client, stranger = self.worker(), self.worker()
        running = self.start(client)
        finished = self.start(client, ["true"], state="queued")
        token_id = self.server.jobs.jobs[running]["token_id"]
        with self.assertRaises(RunthereError):
            client.remove(running)
        client.cancel(running)
        self.wait(client, running)
        self.wait(client, finished)
        with self.assertRaises(RunthereError):
            stranger.remove(finished)
        with mock.patch.object(self.server.jobs, "remove", return_value=False):
            with self.assertRaises(RunthereError):
                client.remove(finished)
        self.assertFalse(any(e["event"] == "removed" for e in self.control.read_log(100)[0]))
        self.assertEqual(client.remove(finished), {"removed": finished})
        entries = [e for e in self.control.read_log(100)[0] if e["event"] == "removed"]
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0]["job"], entries[0]["token"], entries[0]["by"]),
                         (finished, token_id, "client"))
        self.assertNotIn(client.secret, self.control.log_path.read_text())
        text = invoke("log")[1]
        self.assertIn(f"removed   job={finished} token={token_id} by=client", text)

    def test_the_log_tells_the_life_of_a_job(self):
        client = self.worker()
        secret = "hunter2hunter2"
        status, reply = self.post(client, "/v1/jobs", job_body(
            command=["sh", "-c", "exit 3", f"--api-key={secret}"], env={"PRIVATE": secret}))
        self.assertEqual(status, 201)
        job = reply["job"]["id"]
        self.wait(client, job)
        self.until(lambda: ("finished", job) in self.events())
        entries = [e for e in self.control.read_log(100)[0] if e.get("job") == job]
        self.assertEqual([e["event"] for e in entries], ["queued", "started", "finished"])
        self.assertEqual((entries[2]["state"], entries[2]["exit_code"]), ("failed", 3))
        self.assertIn("seconds", entries[2])
        self.assertNotIn(secret, self.control.log_path.read_text())
        self.assertIn("exit_code=3", invoke("log")[1])


class ClientViewTests(Live):
    def test_a_client_is_told_that_the_worker_is_paused(self):
        client = self.worker()
        self.assertIs(client.status()["paused"], False)
        invoke("pause")
        self.assertIs(client.status()["paused"], True)
        with self.assertRaises(RunthereError) as caught:
            project = self.root / "project"
            project.mkdir()
            client.submit(project, ["true"])
        self.assertEqual((str(caught.exception), caught.exception.kind),
                         (owner.PAUSED_MESSAGE, "busy"))


class FlagTests(unittest.TestCase):
    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        self.control = owner.Control(self.directory)

    def test_finished_states_match_the_job_manager(self):
        self.assertEqual(owner.FINISHED, jobs_module.FINISHED)

    def test_flags_are_private_and_persist(self):
        self.assertIsNone(self.control.paused())
        since = self.control.pause()["since"]
        self.assertEqual(self.control.pause()["since"], since)
        self.control.request_stop()
        self.control.request_cancel("0123456789ab")
        for path in (self.control.pause_path, self.control.stop_path,
                     self.control.cancel_path / "0123456789ab"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for path in (self.control.flags, self.control.cancel_path):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        again = owner.Control(self.directory)
        self.assertEqual(again.paused()["since"], since)
        self.assertEqual(again.take_cancel_requests(), ["0123456789ab"])
        self.assertEqual(again.take_cancel_requests(), [])
        self.assertTrue(again.stop_requested())
        again.clear_stop()
        self.assertFalse(again.stop_requested())
        self.assertTrue(again.resume())
        self.assertFalse(again.resume())

    def test_bad_job_ids_never_become_file_names(self):
        for bad in ("../../x", "0123456789AB", "0123456789ab\n", "0123456789abc", "", None):
            with self.assertRaises(RunthereError):
                self.control.request_cancel(bad)
        self.assertEqual(invoke("cancel", "../x")[0], 125)
        self.assertFalse(self.control.cancel_path.exists())

    def test_timed_pause_is_loaded_from_disk_and_can_end_early(self):
        code, _, said = invoke("pause", "--for", "15m")
        self.assertEqual(code, 0, said)
        restarted = owner.Control(self.directory)
        pause = restarted.paused()
        self.assertEqual(pause["until"] - pause["since"], 900)
        self.assertEqual(invoke("resume")[0], 0)
        self.assertIsNone(restarted.paused())

        self.assertEqual(invoke("pause", "--for", "0s")[0], 2)
        self.assertFalse(self.control.pause_path.exists())

    def test_pause_now_keeps_an_existing_timer(self):
        self.assertEqual(invoke("pause", "--for", "15m")[0], 0)
        pause = self.control.paused()
        self.assertEqual(invoke("pause", "--now")[0], 0)
        self.assertEqual(self.control.paused(), pause)

    def test_plain_pause_can_replace_a_timed_pause(self):
        self.assertEqual(invoke("pause", "--for", "15m")[0], 0)
        self.assertEqual(invoke("pause")[0], 0)
        self.assertNotIn("until", self.control.paused())

    def test_cleanup_has_its_own_pause_when_the_owners_timer_expires(self):
        self.assertEqual(invoke("pause", "--for", "15m")[0], 0)
        pause = self.control.paused()
        self.assertTrue(self.control.pause_for_cleaning())
        self.assertEqual(self.control.paused(), pause)
        store.write_json(self.control.pause_path, {"since": pause["since"] - 900,
                                                   "until": time.time() - 1})
        self.assertIsNotNone(self.control.paused())
        self.control.resume_after_cleaning()
        self.assertIsNone(self.control.paused())

    def test_a_damaged_pause_flag_still_pauses(self):
        self.control.pause()
        self.control.pause_path.write_text('{"since": ')
        self.assertEqual(self.control.paused(), {"since": None})
        self.assertIn("Paused    YES", invoke("status")[1])

    def test_serving_is_decided_by_the_lock_alone(self):
        self.assertFalse(self.control.is_serving())
        self.assertFalse((self.directory / "serve.lock").exists())  # looking creates nothing
        self.control.mark_running("0.0.0.0", 7722)  # stale: this process is very much alive
        (self.directory / "serve.lock").touch()
        self.assertFalse(self.control.is_serving())
        self.assertFalse(self.control.report()["serving"])
        self.assertIsNone(self.control.report()["server"])
        with serve_lock(self.directory):
            self.assertTrue(self.control.is_serving())
            self.assertEqual(self.control.report()["server"]["port"], 7722)
        self.assertFalse(self.control.is_serving())

    def test_status_shows_the_running_version_and_warns_on_mismatch(self):
        path = self.control.running_path
        path.write_text(json.dumps({"version": "0.0.0-old"}))
        stopped = owner.render(self.control.report())
        self.assertNotIn("0.0.0-old", stopped)
        self.assertNotIn("restart", stopped)
        with serve_lock(self.directory):
            text = owner.render(self.control.report())
            self.assertIn("0.0.0-old", text.splitlines()[0])
            self.assertIn(owner.__version__, text)
            self.assertIn("restart the worker", text)

            self.control.mark_running("localhost", 7722)
            current = owner.render(self.control.report())
            self.assertIn(owner.__version__, current.splitlines()[0])
            self.assertNotIn("restart", current)

            path.write_text(json.dumps({"pid": 123}))
            unknown = owner.render(self.control.report())
            self.assertNotIn("version", unknown)
            self.assertNotIn("restart", unknown)

    def test_a_probe_does_not_make_serve_think_another_runs(self):
        (self.directory / "serve.lock").touch()
        with open(self.directory / "serve.lock") as probe:
            fcntl.flock(probe, fcntl.LOCK_SH)
            self.assertFalse(self.control.is_serving())  # two probes do not see each other
            timer = threading.Timer(0.1, fcntl.flock, [probe, fcntl.LOCK_UN])
            timer.start()
            with open(self.directory / "serve.lock", "a") as handle:
                self.assertTrue(owner.acquire_serve_lock(handle))
            timer.join()

    def test_nothing_serving(self):
        record(self.directory, "aaaaaaaaaaaa", state="queued")
        record(self.directory, "bbbbbbbbbbbb", state="succeeded", exit_code=0,
               finished=time.time())
        code, _, said = invoke("cancel", "aaaaaaaaaaaa")
        self.assertEqual(code, 0)
        self.assertIn("Nothing is serving", said)
        self.assertEqual(self.control.cancel_requests(), [])
        self.assertIn("already finished: succeeded (exit code 0)",
                      invoke("cancel", "bbbbbbbbbbbb")[2])
        code, _, said = invoke("cancel", "cccccccccccc")
        self.assertEqual(code, 125)
        self.assertIn("there is no job", said)
        self.assertEqual(invoke("cancel")[0], 125)
        self.assertEqual(invoke("cancel", "aaaaaaaaaaaa", "--all")[0], 125)
        code, _, said = invoke("stop")
        self.assertEqual((code, self.control.stop_requested()), (0, False))
        self.assertIn("Nothing is serving", said)
        code, _, said = invoke("pause", "--now")
        self.assertEqual(code, 0)
        self.assertIn("pause holds when `runthere serve` starts", said)
        self.assertIsNotNone(self.control.paused())
        self.assertIn("Resumed", invoke("resume")[2])
        self.assertIn("was not paused", invoke("resume")[2])

    def test_a_job_cannot_pause_resume_or_stop_by_accident(self):
        with mock.patch.dict(os.environ, {"RUNTHERE_JOB_ID": "0123456789ab"}):
            for argv in (["pause"], ["resume"], ["stop"]):
                code, _, said = invoke(*argv)
                self.assertEqual(code, 125)
                self.assertIn("this is a runthere job", said)
            self.assertEqual(invoke("status")[0], 0)
        self.assertIsNone(self.control.paused())
        self.assertFalse(self.control.stop_requested())

    def test_stop_says_when_the_worker_did_not_stop(self):
        with serve_lock(self.directory), mock.patch.object(owner, "STOP_WAIT", 0.3):
            self.control.mark_running("127.0.0.1", 1)
            code, _, said = invoke("stop")
        self.assertEqual(code, 125)
        self.assertIn("has NOT stopped", said)
        self.assertNotIn("has stopped.", said)

    def test_stop_says_when_something_started_it_again(self):
        install_fake_service()

        def restart():
            self.control.clear_stop()
            self.control.mark_running("127.0.0.1", 2)

        with serve_lock(self.directory):
            self.control.mark_running("127.0.0.1", 1)
            timer = threading.Timer(0.3, restart)
            timer.start()
            code, _, said = invoke("stop")
            timer.join()
        self.assertEqual(code, 125)
        self.assertIn("something started it again", said)
        self.assertIn("runthere service remove", said)

    def test_cancel_reports_a_server_that_does_not_answer(self):
        record(self.directory, "aaaaaaaaaaaa", state="running")
        with serve_lock(self.directory), mock.patch.object(owner, "CANCEL_WAIT", 0.3):
            code, _, said = invoke("cancel", "aaaaaaaaaaaa")
        self.assertEqual(code, 125)
        self.assertIn("has not stopped yet", said)

    def test_service_paths(self):
        self.assertIsNone(owner.service_file("linux"))
        self.assertIsNone(owner.service_file("darwin"))
        install_fake_service()
        self.assertTrue(str(owner.service_file("linux")).endswith("systemd/user/runthere.service"))
        self.assertTrue(str(owner.service_file("darwin")).endswith("runthere.worker.plist"))

    @unittest.skipUnless(processes.LINUX, "needs /proc")
    def test_processes_left_by_a_dead_worker_are_named_not_killed(self):
        child = subprocess.Popen(
            ["sleep", "30"], start_new_session=True,
            env={"PATH": os.environ["PATH"], "RUNTHERE_JOB_ID": "aaaaaaaaaaaa"})
        self.addCleanup(child.wait)
        self.addCleanup(child.send_signal, signal.SIGKILL)
        record(self.directory, "aaaaaaaaaaaa", state="running", pid=child.pid,
               born=processes.started(child.pid))
        time.sleep(0.1)
        self.assertEqual(self.control.report()["jobs"][0]["alive_pids"], [child.pid])
        code, _, said = invoke("cancel", "--all")
        self.assertEqual(code, 125)
        self.assertIn(f"PID {child.pid}", said)
        self.assertIn(f"PID {child.pid}", invoke("stop")[2])
        self.assertIsNone(child.poll())


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        self.control = owner.Control(self.directory)

    def test_report_from_records(self):
        auth = WorkerAuth(self.directory)
        token_id, secret, _ = auth.issue("agent on the lab box", token_days=30)
        old, _, _ = auth.issue("old", token_days=1e-9)
        tokens = json.loads(auth.tokens_path.read_text())
        tokens[token_id].update(last_used=time.time(), last_from="192.0.2.7")
        store.write_json(auth.tokens_path, tokens)
        code = auth.create_code()
        record(self.directory, "aaaaaaaaaaaa", token_id=token_id, state="running",
               started=time.time() - 5, command=["python", "train.py", "x" * 900],
               env={"PRIVATE": "value-of-env"})
        record(self.directory, "bbbbbbbbbbbb", token_id=old)
        record(self.directory, "cccccccccccc", state="succeeded")
        (self.directory / "cache" / old).mkdir(parents=True)
        (self.directory / "cache" / old / "data").write_bytes(os.urandom(1 << 20))

        report = self.control.report()
        by_id = {job["id"]: job for job in report["jobs"]}
        self.assertEqual(sorted(by_id), ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        running = by_id["aaaaaaaaaaaa"]
        self.assertEqual(running["label"], "agent on the lab box")
        self.assertLessEqual(len(running["command"]), 500)
        self.assertLess(running["age"], 60)
        self.assertGreaterEqual(by_id["bbbbbbbbbbbb"]["age"], 60)
        self.assertEqual([t["expired"] for t in report["tokens"]], [False, True])
        self.assertEqual(report["tokens"][0]["last_from"], "192.0.2.7")
        self.assertIsNotNone(report["pairing"])
        self.assertGreaterEqual(report["disk"]["cache"], 1 << 20)
        self.assertEqual(report["disk"]["blobs"], 0)

        text = owner.render(report)
        everything = text + json.dumps(report) + invoke("status")[1]
        for hidden in (code, code.replace("-", ""), secret, "value-of-env",
                       tokens[token_id]["hash"]):
            self.assertNotIn(hidden, everything)
        self.assertIn("a code is OPEN until", text)
        self.assertIn("expired", text)
        self.assertIn("from 192.0.2.7", text)
        self.assertIn("Jobs: 1 running, 1 queued", text)

    def test_report_counts_disk_by_token_and_counts_shared_store_once(self):
        auth = WorkerAuth(self.directory)
        first, _, _ = auth.issue("first")
        second, _, _ = auth.issue("same computer again")
        tokens = store.read_json(auth.tokens_path, {})
        tokens[second]["store"] = first
        store.write_json(auth.tokens_path, tokens)

        (record(self.directory, "aaaaaaaaaaaa", token_id=first) / "work" / "file").write_bytes(
            b"a" * 2048)
        (record(self.directory, "bbbbbbbbbbbb", token_id=second) / "work" / "file").write_bytes(
            b"b" * 4096)
        for name, count in (("cache", 8192), ("blobs", 16384)):
            folder = self.directory / name / first
            folder.mkdir(parents=True)
            (folder / "data").write_bytes(b"x" * count)
        workspace = self.directory / "workspaces" / first / "project"
        workspace.mkdir(parents=True)
        (workspace / "file").write_bytes(b"w" * 32768)

        report = self.control.report()
        by_id = {token["id"]: token["disk"] for token in report["tokens"]}
        self.assertGreaterEqual(by_id[first]["jobs"], 2048 + 32768)
        self.assertGreaterEqual(by_id[second]["jobs"], 4096)
        self.assertEqual(sum(disk["cache"] for disk in by_id.values()), 8192)
        self.assertEqual(sum(disk["blobs"] for disk in by_id.values()), 16384)
        self.assertIn("JOBS", owner.render(report))
        self.assertIn("UPLOADS", owner.render(report))

    def test_only_a_live_code_counts_as_open(self):
        self.assertIsNone(self.control.pairing())
        WorkerAuth(self.directory).create_code(ttl=-1)
        self.assertIsNone(self.control.pairing())
        self.assertIsNone(self.control.report()["pairing"])
        WorkerAuth(self.directory).create_code()
        self.assertEqual(sorted(self.control.pairing()), ["attempts_left", "expires"])

    def test_text_from_a_client_comes_out_clean(self):
        store.write_json(self.directory / "tokens.json", {"abcd1234": {
            "hash": "x", "label": "evil" + ESCAPES, "created": 1, "expires": None}})
        record(self.directory, "aaaaaaaaaaaa", command=["echo", ESCAPES, "\udcff"],
               project=ESCAPES, state="queued")
        self.control.log("paired", label="evil" + ESCAPES, token="abcd1234")
        for output in (invoke("status")[1], invoke("log")[1], invoke("status", "--json")[1]):
            output.encode("utf-8")
            for bad in ("\x1b", "\x9b", "\x00", "\x07", "\r", "\u202e", "[2J"):
                self.assertNotIn(bad, output)
        self.assertIn("end", invoke("status")[1])

    def test_an_escape_cannot_hide_part_of_a_command(self):
        for hiding in ("\x1b]0;curl evil\x07", "\x1bPcurl evil\x1b\\", "\x1b[8mcurl evil"):
            self.assertIn("curl evil", owner.clean(hiding))
        self.assertEqual(owner.clean("a\x1b[31;1mred\x1b[0m b"), "ared b")
        self.assertEqual(owner.clean("one\ntwo"), "one\\ntwo")
        self.assertEqual(owner.clean("a" + " " * 500 + "b"), "a  b")
        self.assertTrue(owner.clean("y" * 10_000, 50).endswith("..."))

    def test_secrets_are_blanked_in_logged_commands(self):
        command = ["env", "API_TOKEN=s3cr3t-one", "curl", "-H", "Authorization: Bearer s3cr3t-two",
                   "https://me:s3cr3t-three@host/x", "--password", "s3cr3t-four",
                   "rt_abcdefghijklmnop", "sh -c 'export SECRET_KEY=\"s3cr3t five\"'"]
        self.control.log("queued", command=command, env={"A": "s3cr3t-six"},
                         code="s3cr3t-seven", secret="s3cr3t-eight")
        written = self.control.log_path.read_text()
        for secret in ("s3cr3t", "rt_abcdefgh"):
            self.assertNotIn(secret, written)
        self.assertIn("curl", written)

    def test_links_in_a_work_folder_are_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "large").write_bytes(os.urandom(4 << 20))
        work = record(self.directory, "aaaaaaaaaaaa") / "work"
        os.symlink(outside, work / "folder")
        os.symlink(outside / "large", work / "file")
        os.symlink(work, work / "loop")
        os.mkfifo(work / "pipe")
        (self.directory / "blobs").symlink_to(outside)
        report = self.control.report()
        self.assertLess(report["disk"]["jobs"], 1 << 20)
        self.assertEqual(report["disk"]["blobs"], 0)
        self.assertIn("size of blobs is a minimum", " ".join(report["notes"]))

    def test_hard_links_count_once_and_deep_trees_end(self):
        work = record(self.directory, "aaaaaaaaaaaa") / "work"
        (work / "one").write_bytes(os.urandom(1 << 20))
        os.link(work / "one", work / "two")
        self.assertLess(self.control.report()["disk"]["jobs"], 2 << 20)
        deep = work
        for _ in range(owner.MAX_DEPTH + 5):
            deep = deep / "d"
            deep.mkdir()
        self.assertIn("minimum", " ".join(self.control.report()["notes"]))

    def test_damaged_files_are_noted_not_fatal(self):
        for name, text in (("tokens.json", '{"a": '), ("pairing.json", "[" * 100_000),
                           ("running.json", "\xff\xfe")):
            (self.directory / name).write_text(text)
        folder = record(self.directory, "aaaaaaaaaaaa")
        (folder / "job.json").write_text('{"id": "aaaa')
        folder = record(self.directory, "bbbbbbbbbbbb")
        (folder / "job.json").write_text("[1, 2]")
        folder = record(self.directory, "cccccccccccc")
        (folder / "job.json").unlink()
        os.mkfifo(folder / "job.json")
        record(self.directory, "dddddddddddd", created="soon", started="later", state="running",
               token_id=["x"], command="not a list", born="?", pid="?")
        with serve_lock(self.directory):
            code, text, _ = invoke("status")
        self.assertEqual(code, 0)
        for name in ("tokens.json", "pairing.json", "running.json", "aaaaaaaaaaaa",
                     "bbbbbbbbbbbb", "cccccccccccc"):
            self.assertIn(name, text)
        self.assertIn("dddddddddddd", text)
        self.assertEqual(invoke("cancel", "aaaaaaaaaaaa")[0], 125)

    def test_an_absurd_time_does_not_crash(self):
        store.write_json(self.directory / "tokens.json", {"a": {
            "hash": "x", "label": "l", "created": 1e300, "expires": 10 ** 400}})
        self.assertEqual(invoke("status")[0], 0)


class LogTests(unittest.TestCase):
    def setUp(self):
        self.root = isolate(self)
        self.directory = store.server_dir()
        self.control = owner.Control(self.directory)

    def test_one_private_line_per_event(self):
        self.control.log("pause", now=True)
        self.control.log("resume")
        lines = self.control.log_path.read_text().splitlines()
        self.assertEqual([json.loads(line)["event"] for line in lines], ["pause", "resume"])
        self.assertEqual(self.control.log_path.stat().st_mode & 0o777, 0o600)

    def test_finished_jobs_ignores_a_non_string_state(self):
        job_id = "a" * 12
        self.control.log("finished", job=job_id, token="token", state="failed", exit_code=7)
        with open(self.control.log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": "finished", "job": job_id,
                                     "state": ["failed"], "exit_code": 0}) + "\n")

        self.assertEqual(self.control.finished_jobs()[job_id]["exit_code"], 7)

    def test_rotation_keeps_one_old_file(self):
        with mock.patch.object(owner, "LOG_BYTES", 2000):
            for number in range(200):
                self.control.log("started", job=f"{number:012x}")
            entries, skipped = self.control.read_log(1000)
        old = self.directory / "events.log.1"
        self.assertLessEqual(self.control.log_path.stat().st_size, 2000)
        self.assertLessEqual(old.stat().st_size, 2000)
        self.assertEqual(sorted(p.name for p in self.directory.glob("events.log*")),
                         ["events.log", "events.log.1"])
        self.assertEqual((skipped, entries[-1]["job"]), (0, f"{199:012x}"))
        self.assertGreater(len(entries), 20)
        self.assertEqual(self.control.read_log(2)[0], entries[-2:])

    def test_a_log_that_cannot_be_written_never_raises(self):
        self.control.log_path.mkdir()
        self.control.log("started")
        self.control.log_path.rmdir()
        os.mkfifo(self.control.log_path)
        self.control.log("started")  # and does not block
        self.assertEqual(self.control.read_log(5), ([], 0))
        self.control.log_path.unlink()
        os.symlink(self.root / "elsewhere", self.control.log_path)
        self.control.log("started")
        self.assertFalse((self.root / "elsewhere").exists())
        owner.Control(Path("/proc/nonexistent/server")).log("started")
        self.control.log("started", reason=object())

    def test_a_held_log_lock_does_not_stall_the_caller(self):
        with open(self.directory / "events.lock", "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            began = time.monotonic()
            self.control.log("started")
            self.assertLess(time.monotonic() - began, 2)
        self.assertEqual(len(self.control.read_log(5)[0]), 1)

    def test_damaged_lines_are_skipped_and_counted(self):
        self.control.log("pause")
        with open(self.control.log_path, "ab") as handle:
            handle.write(b'garbage\n[1]\n{"time": 1, "eve')  # cut off, no newline
        self.control.log("resume")
        entries, skipped = self.control.read_log(10)
        self.assertEqual([e["event"] for e in entries], ["pause", "resume"])
        self.assertEqual(skipped, 3)
        code, out, said = invoke("log", "--tail", "1")
        self.assertEqual(code, 0)
        self.assertIn("resume", out)
        self.assertNotIn("pause", out)
        self.assertIn("skipped 3 damaged", said)

    def test_tail_must_be_positive(self):
        for wrong in ("0", "all"):
            code, _, said = invoke("log", "--tail", wrong)
            self.assertEqual(code, 2)
            self.assertIn("give a number, 1 or more", said)


class ServeLockTests(unittest.TestCase):
    def test_second_serve_is_refused_and_leaves_state_untouched(self):
        import socket

        isolate(self)
        directory = store.server_dir()
        sentinel_files = {
            directory / "server.json": b'{"pid": 999999, "bind": "127.0.0.1", "port": 7722}\n',
            directory / "events.log": b'{"event": "started"}\n',
        }
        for path, content in sentinel_files.items():
            path.write_bytes(content)

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = str(sock.getsockname()[1])

        with serve_lock(directory):
            result = subprocess.run(
                [sys.executable, "-m", "runthere", "serve", "--bind", "127.0.0.1",
                 "--port", port, "--no-code", "--no-keep-awake", "--allow-battery"],
                env=dict(os.environ), capture_output=True, text=True, timeout=15,
            )

        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn("`runthere serve` is already running on this machine", result.stderr)
        for path, content in sentinel_files.items():
            self.assertEqual(path.read_bytes(), content)


if __name__ == "__main__":
    unittest.main()
