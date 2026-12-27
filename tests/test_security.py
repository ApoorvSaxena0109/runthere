"""Regression tests for the security findings about the worker and the command line."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import runthere
from runthere import RunthereError, cli, store
from runthere.auth import WorkerAuth
from runthere.jobs import FINISHED, JobManager
from runthere.server import WorkerServer
from helpers import free_port
from test_cli import environment
from workercase import WorkerCase

PACKAGE_PARENT = str(Path(runthere.__file__).resolve().parents[1])
LINUX = os.path.isdir("/proc/self")

# A child in a process group of its own, as GNU `timeout` makes itself, that ignores nothing.
OWN_GROUP = "import os,time; os.setpgrp(); open('pid','w').write(str(os.getpid())); time.sleep(60)"
# A child that leaves the session altogether, as a daemon does.
OWN_SESSION = "import os,time; os.setsid(); open('pid','w').write(str(os.getpid())); time.sleep(60)"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers signal 0
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return not LINUX


def temporary_directory(case: unittest.TestCase) -> Path:
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    return Path(temporary.name).resolve()


def until(condition, seconds: float = 20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    return condition()


def background(script: str) -> list:
    """A shell that starts `script` in Python behind it and then waits for it."""
    return ["sh", "-c", '"$0" -c "$1" & wait', sys.executable, script]


def leave_behind(script: str) -> list:
    """A shell that starts `script` and ends as soon as it is running."""
    return ["sh", "-c", '"$0" -c "$1" >/dev/null 2>&1 & while [ ! -s pid ]; do sleep 0.05; done',
            sys.executable, script]


class JobCase(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        self.pids: list[int] = []
        self.addCleanup(self.kill_leftovers)

    def kill_leftovers(self):
        for pid in self.pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def manager(self, **options) -> JobManager:
        jobs = JobManager(self.root / "jobs", self.root / "cache", **options)
        self.addCleanup(jobs.shutdown)
        return jobs

    def start(self, jobs: JobManager, command: list, env: dict | None = None,
              timeout: int | None = None, token: str = "t") -> dict:
        job = jobs.create(token, command, env or {}, timeout, False)
        jobs.enqueue(job)
        return job

    def child_of(self, jobs: JobManager, job: dict, name: str = "pid") -> int:
        path = jobs.directory(job["id"]) / "work" / name

        def read():
            with contextlib.suppress(OSError, ValueError):
                return int(path.read_text())

        pid = until(read)
        self.assertTrue(pid, "the job did not start its child")
        self.pids.append(pid)
        return pid

    def finished(self, job: dict) -> str:
        record = self.root / "jobs" / job["id"] / "job.json"

        # The state in memory changes just before the record is written, through a
        # temporary file that is then renamed: wait for both.
        def saved():
            with contextlib.suppress(OSError, ValueError):
                return json.loads(record.read_text())["state"] == job["state"]

        self.assertTrue(until(lambda: job["state"] in FINISHED and saved()), job["state"])
        return job["state"]

    def assert_gone(self, pid: int):
        self.assertTrue(until(lambda: not alive(pid), 10), f"process {pid} survived")


class JobProcessTests(JobCase):
    def test_cancel_stops_a_child_in_another_process_group(self):
        jobs = self.manager()
        job = self.start(jobs, background(OWN_GROUP))
        child = self.child_of(jobs, job)
        jobs.cancel(job)
        self.assertEqual(self.finished(job), "cancelled")
        self.assert_gone(child)

    def test_a_timeout_stops_a_child_in_another_process_group(self):
        jobs = self.manager()
        job = self.start(jobs, background(OWN_GROUP), timeout=2)
        child = self.child_of(jobs, job)
        self.assertEqual(self.finished(job), "timeout")
        self.assert_gone(child)

    def test_revocation_stops_a_child_in_another_process_group(self):
        revoked: list = []
        jobs = self.manager(exists=lambda token_id: not revoked)
        job = self.start(jobs, background(OWN_GROUP))
        child = self.child_of(jobs, job)
        revoked.append(True)
        self.assertEqual(self.finished(job), "cancelled")
        self.assert_gone(child)

    def test_the_end_of_a_job_stops_what_it_left_behind(self):
        jobs = self.manager()
        job = self.start(jobs, leave_behind(OWN_GROUP))
        child = self.child_of(jobs, job)
        self.assertEqual(self.finished(job), "succeeded")
        self.assert_gone(child)

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_the_end_of_a_job_stops_a_child_that_started_its_own_session(self):
        jobs = self.manager()
        job = self.start(jobs, leave_behind(OWN_SESSION))
        child = self.child_of(jobs, job)
        self.assertEqual(self.finished(job), "succeeded")
        self.assert_gone(child)

    def test_shutdown_stops_a_child_in_another_process_group(self):
        jobs = self.manager()
        job = self.start(jobs, background(OWN_GROUP))
        child = self.child_of(jobs, job)
        jobs.shutdown()
        self.assert_gone(child)

    def test_a_client_cannot_give_its_job_another_jobs_name(self):
        jobs = self.manager()
        job = self.start(jobs, ["sh", "-c", "echo $RUNTHERE_JOB_ID"],
                         env={"RUNTHERE_JOB_ID": "000000000000"})
        self.finished(job)
        self.assertEqual((jobs.directory(job["id"]) / "output.log").read_text(), job["id"] + "\n")


class CrashTests(JobCase):
    """The worker dies without any chance to clean up, and is started again."""

    def crash_with_a_running_job(self) -> tuple[str, int]:
        script = (
            "import os, signal, sys, time\n"
            "from pathlib import Path\n"
            "from runthere.jobs import JobManager\n"
            "root = Path(sys.argv[1])\n"
            "jobs = JobManager(root / 'jobs', root / 'cache')\n"
            "job = jobs.create('t', ['sh', '-c', 'echo $$ > pid; exec sleep 60'], {}, None, False)\n"
            "jobs.enqueue(job)\n"
            "path = jobs.directory(job['id']) / 'work' / 'pid'\n"
            "record = jobs.directory(job['id']) / 'job.json'\n"
            "while not (path.exists() and path.read_text().strip() and 'born' in record.read_text()):\n"
            "    time.sleep(0.05)\n"
            "print(job['id'], path.read_text().strip(), flush=True)\n"
            "os.kill(os.getpid(), signal.SIGKILL)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(self.root)], capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": PACKAGE_PARENT}, timeout=60,
        )
        job_id, pid = result.stdout.split()
        self.pids.append(int(pid))
        self.assertTrue(alive(int(pid)))
        return job_id, int(pid)

    def test_a_restart_stops_the_jobs_a_crash_left_running(self):
        job_id, pid = self.crash_with_a_running_job()
        jobs = self.manager()
        self.assertEqual(jobs.get(job_id, "t")["state"], "lost")
        self.assert_gone(pid)

    def test_the_recorded_process_is_enough_where_there_is_no_proc(self):
        job_id, pid = self.crash_with_a_running_job()
        with mock.patch("runthere.processes.marked", return_value=False):
            self.manager()
        self.assert_gone(pid)

    def test_a_reused_process_number_is_left_alone(self):
        stranger = subprocess.Popen(["sleep", "60"], start_new_session=True)
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        first = self.manager()
        job = first.create("t", ["true"], {}, None, False)
        first.shutdown()
        first._update(job, state="running", pid=stranger.pid, born="some other time")
        self.manager()
        self.assertIsNone(stranger.poll())


class DamagedRecordTests(JobCase):
    def test_damaged_job_records_do_not_stop_the_worker(self):
        first = self.manager()
        good = first.create("t", ["true"], {}, None, False)
        first.shutdown()
        for name, text in (("aaaaaaaaaaaa", ""), ("bbbbbbbbbbbb", "[1, 2]"),
                           ("cccccccccccc", '{"id": "cccccccccccc"}'), ("dddddddddddd", "{")):
            (self.root / "jobs" / name).mkdir()
            (self.root / "jobs" / name / "job.json").write_text(text)
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            jobs = self.manager()
        self.assertEqual(list(jobs.jobs), [good["id"]])
        self.assertIn("aaaaaaaaaaaa", errors.getvalue())

    def test_state_reaches_the_disk_before_it_replaces_the_old_file(self):
        calls: list = []
        with mock.patch.object(store.os, "fsync", lambda fd: calls.append("fsync")):
            with mock.patch.object(store.os, "replace", lambda a, b: calls.append("replace")):
                store.write_json(self.root / "state.json", {})
        self.assertEqual(calls, ["fsync", "replace"])


class SecretTests(JobCase):
    def records(self) -> bytes:
        return b"".join(p.read_bytes() for p in (self.root / "jobs").rglob("*") if p.is_file())

    def test_env_values_are_never_written_to_the_job_record(self):
        jobs = self.manager()
        job = self.start(jobs, ["sleep", "30"], env={"HF_TOKEN": "canary-7d1f"})
        self.assertTrue(until(lambda: job["state"] == "running"))
        self.assertNotIn(b"canary-7d1f", self.records())
        jobs.cancel(job)
        self.finished(job)
        self.assertNotIn(b"canary-7d1f", self.records())

    def test_the_owners_keys_do_not_reach_jobs_through_the_allowed_prefixes(self):
        secrets = {"NVIDIA_API_KEY": "k1", "CONDA_TOKEN": "k2", "XDG_SECRET_THING": "k3",
                   "LC_MY_PASSWORD": "k4", "NVIDIA_NIM_ENDPOINT": "k5"}
        wanted = {"NVIDIA_VISIBLE_DEVICES": "0", "CUDA_VISIBLE_DEVICES": "0", "LC_ALL": "C",
                  "NVIDIA_DRIVER_CAPABILITIES": "compute"}
        with mock.patch.dict(os.environ, {**secrets, **wanted}):
            jobs = self.manager()
            job = self.start(jobs, ["env"])
            self.finished(job)
        seen = (jobs.directory(job["id"]) / "output.log").read_text().splitlines()
        names = {line.partition("=")[0] for line in seen}
        self.assertEqual(names & set(secrets), set())
        self.assertEqual(names & set(wanted), set(wanted))


STUB_DOCKER = """#!/bin/sh
log="%s"
echo "$0 $*" >> "$log/argv"
echo "$PWD" >> "$log/cwd"
previous=""
for argument in "$@"; do
    if [ "$previous" = "--env-file" ]; then
        cp "$argument" "$log/env-file"
        ls -l "$argument" | cut -c1-10 > "$log/env-mode"
    fi
    previous="$argument"
done
"""


class DockerCase(JobCase):
    """Docker mode against a stand-in that records how it was called."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "log"
        self.bin = self.root / "bin"
        self.log.mkdir()
        self.bin.mkdir()
        (self.bin / "docker").write_text(STUB_DOCKER % self.log)
        (self.bin / "docker").chmod(0o755)

    def path(self, *entries: str) -> None:
        patch = mock.patch.dict(os.environ, {"PATH": os.pathsep.join(entries)})
        patch.start()
        self.addCleanup(patch.stop)


class DockerTests(DockerCase):
    def test_env_values_stay_off_the_docker_command_line(self):
        self.path(str(self.bin), os.environ["PATH"])
        jobs = self.manager(docker_image="image")
        job = self.start(jobs, ["true"], env={"HF_TOKEN": "canary-93ab", "SPACES": " a # 'b' = c "})
        self.assertEqual(self.finished(job), "succeeded")
        self.assertNotIn("canary-93ab", (self.log / "argv").read_text())
        settings = (self.log / "env-file").read_text().splitlines()
        self.assertIn("HF_TOKEN=canary-93ab", settings)
        self.assertIn("SPACES= a # 'b' = c ", settings)
        self.assertIn(f"RUNTHERE_JOB_ID={job['id']}", settings)
        self.assertIn("HOME=/tmp", settings)
        self.assertEqual((self.log / "env-mode").read_text().strip(), "-rw-------")
        left = [p for p in (self.root / "jobs").rglob("*") if p.is_file()]
        self.assertFalse([p for p in left if b"canary-93ab" in p.read_bytes()])

    def test_a_line_break_cannot_smuggle_a_line_into_the_env_file(self):
        self.path(str(self.bin), os.environ["PATH"])
        jobs = self.manager(docker_image="image")
        job = self.start(jobs, ["true"], env={"A": "one\nAWS_SECRET_ACCESS_KEY"})
        self.assertEqual(self.finished(job), "failed")
        self.assertFalse((self.log / "argv").exists() and "run" in (self.log / "argv").read_text())
        self.assertIn("line break", (jobs.directory(job["id"]) / "output.log").read_text())

    def test_an_uploaded_file_cannot_stand_in_for_docker(self):
        self.path("", ".", str(self.bin), "/usr/bin", "/bin")
        jobs = self.manager(docker_image="image")
        job = jobs.create("t", ["true"], {}, None, False)
        planted = jobs.directory(job["id"]) / "work" / "docker"
        planted.write_text(f"#!/bin/sh\ntouch {self.root}/escaped\n")
        planted.chmod(0o755)
        jobs.enqueue(job)
        self.assertEqual(self.finished(job), "succeeded")
        self.assertFalse((self.root / "escaped").exists())
        self.assertIn(f"{self.bin}/docker run", (self.log / "argv").read_text())
        self.assertNotIn(str(jobs.directory(job["id"]) / "work") + "\n",
                         (self.log / "cwd").read_text())


class DockerSubmissionTests(WorkerCase):
    def test_docker_mode_refuses_a_value_with_a_line_break_at_once(self):
        worker = self.worker()
        self.server.jobs.docker_image = "image"
        with self.assertRaisesRegex(RunthereError, "line break"):
            worker.submit(self.project, ["true"], env={"A": "one\ntwo"})
        with self.assertRaisesRegex(RunthereError, "too long"):
            worker.submit(self.project, ["true"], env={"A": "x" * 70_000})
        self.assertEqual(worker.jobs(), [])


class CleanupTests(JobCase):
    LOCKED = "mkdir -p mod/pkg && echo secret > mod/pkg/data && chmod -R a-w mod"

    def test_rm_removes_what_a_job_made_read_only(self):
        outside = self.root / "outside"
        outside.mkdir()
        outside.chmod(0o500)
        self.addCleanup(outside.chmod, 0o700)
        jobs = self.manager()
        job = self.start(jobs, ["sh", "-c", f"{self.LOCKED} && ln -s '{outside}' link"
                                            " && chmod 000 mod"])
        self.assertEqual(self.finished(job), "succeeded")
        self.assertTrue(jobs.remove(job["id"]))
        self.assertFalse(jobs.directory(job["id"]).exists())
        self.assertEqual(outside.stat().st_mode & 0o777, 0o500)

    def test_rm_keeps_the_job_known_while_files_remain(self):
        jobs = self.manager()
        job = self.start(jobs, ["true"])
        self.finished(job)
        with mock.patch("runthere.jobs.shutil.rmtree"):
            self.assertFalse(jobs.remove(job["id"]))
        self.assertIsNotNone(jobs.get(job["id"], "t"))
        self.assertTrue((jobs.directory(job["id"]) / "job.json").exists())
        self.assertTrue(jobs.remove(job["id"]))

    def test_the_cache_of_a_token_that_is_gone_is_removed(self):
        active = {"gone", "kept", "busy"}
        jobs = self.manager(is_active=lambda token_id: token_id in active,
                            exists=lambda token_id: True)
        for token in ("gone", "kept"):
            job = self.start(jobs, ["sh", "-c", f'cd "$RUNTHERE_CACHE" && {self.LOCKED}'],
                             token=token)
            self.assertEqual(self.finished(job), "succeeded")
        running = self.start(jobs, ["sleep", "30"], token="busy")
        self.assertTrue(until(lambda: running["state"] == "running"))
        active -= {"gone", "busy"}
        jobs.purge(7)
        self.assertFalse((self.root / "cache" / "gone").exists())
        self.assertTrue((self.root / "cache" / "kept" / "mod" / "pkg" / "data").exists())
        self.assertTrue((self.root / "cache" / "busy").exists())
        jobs.cancel(running)


class ServeTests(JobCase):
    """A real `runthere serve` process, stopped the ways an owner stops it."""

    def serve(self) -> tuple[subprocess.Popen, Path]:
        port, home = free_port(), self.root / "worker"
        log = self.root / "serve.log"
        with open(log, "w") as out:
            server = subprocess.Popen(
                [sys.executable, "-m", "runthere", "serve", "--bind", "127.0.0.1",
                 "--port", str(port), "--no-keep-awake", "--allow-battery"],
                env=environment(home), stdout=out, stderr=subprocess.STDOUT,
                preexec_fn=lambda: [signal.signal(s, signal.SIG_DFL)
                                    for s in (signal.SIGINT, signal.SIGHUP)],
            )
        self.addCleanup(server.wait, 30)
        self.addCleanup(server.kill)
        self.assertTrue(until(lambda: "Waiting for jobs" in log.read_text()), log.read_text())
        code = log.read_text().split("Pairing code:")[1].split()[0]
        client = environment(self.root / "client")
        subprocess.run(
            [sys.executable, "-m", "runthere", "pair", "--ip", "127.0.0.1", "--port", str(port)],
            env=client, input=code + "\n", check=True, capture_output=True, text=True, timeout=60,
        )
        subprocess.run(
            [sys.executable, "-m", "runthere", "run", "-d", "--", "sh", "-c",
             "trap '' TERM; echo $$ > pid; exec sleep 60"],
            env=client, cwd=self.project(), check=True, capture_output=True, timeout=60,
        )
        return server, home / "server" / "jobs"

    def project(self) -> Path:
        path = self.root / "project"
        path.mkdir(exist_ok=True)
        return path

    def job_pid(self, jobs: Path) -> int:
        def read():
            with contextlib.suppress(OSError, ValueError):
                return int(next(jobs.glob("*/work/pid")).read_text())
            return None

        pid = until(lambda: next(jobs.glob("*/work/pid"), None) and read())
        self.pids.append(pid)
        return pid

    def stopped_twice(self, signum: int):
        server, jobs = self.serve()
        pid = self.job_pid(jobs)
        server.send_signal(signum)
        time.sleep(0.5)  # while it is still waiting for the job to end
        server.send_signal(signum)
        server.wait(30)
        self.assert_gone(pid)
        record = json.loads(next(jobs.glob("*/job.json")).read_text())
        self.assertEqual(record["state"], "cancelled")

    def test_a_second_ctrl_c_does_not_orphan_the_job(self):
        self.stopped_twice(signal.SIGINT)

    def test_a_closed_terminal_does_not_orphan_the_job(self):
        self.stopped_twice(signal.SIGHUP)


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.root = temporary_directory(self)
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_revoking_everything_also_closes_pairing(self):
        for tokens in (0, 1):
            auth = WorkerAuth(store.server_dir())
            for _ in range(tokens):
                auth.issue("x")
            auth.create_code()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["revoke", "--all"]), 0)
            self.assertFalse(auth.pairing_path.exists(), tokens)


class CommandLineTests(unittest.TestCase):
    """Other users of a machine can read the arguments of every process on it."""

    def setUp(self):
        self.root = temporary_directory(self)
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root)})
        patch.start()
        self.addCleanup(patch.stop)

    def stderr_of(self, *argv: str) -> str:
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            cli.main(list(argv))
        return errors.getvalue()

    def test_a_code_or_token_given_as_an_argument_is_warned_about(self):
        closed = str(free_port())
        self.assertIn("visible to other users",
                      self.stderr_of("pair", "--ip", "127.0.0.1", "--port", closed,
                                     "--code", "ABCD-EFGH"))
        self.assertIn("visible to other users", self.stderr_of("login", "rt_nonsense"))

    def test_a_secret_given_with_env_is_warned_about_without_being_repeated(self):
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(cli.parse_env(["BATCH=32"]), {"BATCH": "32"})
        self.assertEqual(errors.getvalue(), "")
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            cli.parse_env(["HF_TOKEN=canary-55"])
        self.assertIn("--env HF_TOKEN", errors.getvalue())
        self.assertNotIn("canary-55", errors.getvalue())

    def test_the_help_says_arguments_are_visible(self):
        for command in ("pair", "login", "run"):
            with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
                cli.main([command, "--help"])
            self.assertIn("visible to other users", " ".join(out.getvalue().split()), command)


class FairQueueTests(JobCase):
    def until(self, met) -> None:
        deadline = time.monotonic() + 20
        while not met():
            self.assertLess(time.monotonic(), deadline, "it never happened")
            time.sleep(0.02)

    def test_ready_tokens_take_turns_and_keep_each_tokens_order(self):
        jobs = self.manager(slots=0)
        first = self.start(jobs, ["true"], token="a")
        second = self.start(jobs, ["true"], token="a")

        self.assertEqual(jobs._take_pending(), (first["id"], "a"))
        jobs._release_token("a", started=True)
        other = self.start(jobs, ["true"], token="b")

        self.assertEqual(jobs._take_pending(), (other["id"], "b"))
        jobs._release_token("b", started=True)
        self.assertEqual(jobs._take_pending(), (second["id"], "a"))

    def test_a_finished_job_leaves_the_token_to_the_thread_that_took_its_next_one(self):
        jobs = self.manager(slots=2)
        first = self.start(jobs, ["sleep", "1"], token="a")
        self.until(lambda: first["state"] == "running")
        paused = mock.patch.object(jobs.control, "paused", return_value={"at": 0})
        paused.start()
        self.addCleanup(paused.stop)
        second = self.start(jobs, ["true"], token="a")
        self.until(lambda: "a" in jobs.dispatching_tokens)  # held by the free thread
        third = self.start(jobs, ["true"], token="a")
        self.assertEqual(self.finished(first), "succeeded")
        time.sleep(0.5)  # for the thread that ran it to take what it can
        self.assertEqual(jobs.pending, {"a": [third["id"]]})
        paused.stop()
        self.assertEqual(self.finished(second), "succeeded")
        self.assertEqual(self.finished(third), "succeeded")


if __name__ == "__main__":
    unittest.main()
