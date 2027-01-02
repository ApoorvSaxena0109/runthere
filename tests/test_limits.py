"""The limits the owner puts on jobs. Loopback only; systemd is a stand-in."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, check, cli, jobs, limits, service, workspace
from runthere.limits import Limits

PYTHON = sys.executable


def stand_in(case: unittest.TestCase, script: str) -> Path:
    """A `systemd-run` of our own at the front of PATH."""
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    folder = Path(temporary.name)
    program = folder / "systemd-run"
    program.write_text("#!/bin/sh\n" + script)
    program.chmod(0o755)
    patch = mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"})
    patch.start()
    case.addCleanup(patch.stop)
    return folder


class JobCase(WorkerCase):
    def run_job(self, command: list, **options) -> tuple:
        """The finished job and what its log holds."""
        worker = self.worker()
        job = worker.submit(self.project, command, **options).job
        job = self.wait(worker, job["id"])
        return job, self.log(job)

    def log(self, job: dict) -> bytes:
        return (self.server.jobs.directory(job["id"]) / "output.log").read_bytes()


class OutputTests(JobCase):
    server_options = {"limits": Limits(log_mb=1)}

    def test_the_start_and_the_end_of_long_output_are_kept(self):
        code = ("import sys\nfor n in range(3 * 1024): sys.stdout.write('x' * 1023 + '\\n')\n"
                "print('THE END')")
        job, log = self.run_job([PYTHON, "-c", code])
        self.assertEqual(job["state"], "succeeded")
        self.assertLess(len(log), (1 << 20) + limits.TAIL_BYTES + 1024)
        self.assertIn(b"keeps 1 MB", log)
        self.assertIn(b"bytes left out", log)
        self.assertTrue(log.endswith(b"THE END\n"))
        self.assertTrue(log.startswith(b"x" * 1023 + b"\n"))

    def test_output_just_past_the_limit_loses_nothing(self):
        code = "import sys; sys.stdout.write('a' * (1 << 20)); sys.stdout.write('tail')"
        log = self.run_job([PYTHON, "-c", code])[1]
        self.assertNotIn(b"bytes left out", log)
        self.assertTrue(log.endswith(b"tail"))

    def test_short_output_is_as_it_was(self):
        job, log = self.run_job(["sh", "-c", "echo one; echo two >&2"])
        self.assertEqual((job["state"], log), ("succeeded", b"one\ntwo\n"))

    def test_output_shows_while_the_job_runs(self):
        worker = self.worker()
        job = worker.submit(self.project, ["sh", "-c", "echo early; sleep 30"]).job
        deadline = time.monotonic() + 10
        while worker.read_log(job["id"], 0, wait=1)[0] != b"early\n":
            self.assertLess(time.monotonic(), deadline)
        worker.cancel(job["id"])
        self.wait(worker, job["id"])

    def test_what_a_job_leaves_behind_does_not_hold_it_open(self):
        began = time.monotonic()
        job, log = self.run_job(["sh", "-c", "sleep 30 & echo done"])
        self.assertEqual((job["state"], log), ("succeeded", b"done\nrunthere: processes the job "
                                               b"left running were stopped when it ended\n"))
        self.assertLess(time.monotonic() - began, 15)


class PriorityTests(JobCase):
    def test_jobs_run_at_a_lower_priority(self):
        wanted = max(10, os.getpriority(os.PRIO_PROCESS, 0))
        # The worker lowers it after the job has started, later on a busy machine.
        code = ("import os, time\nfor _ in range(100):\n"
                "    seen = os.getpriority(os.PRIO_PROCESS, 0)\n"
                f"    if seen == {wanted}: break\n"
                "    time.sleep(0.1)\nprint(seen)")
        self.assertEqual(self.run_job([PYTHON, "-c", code])[1].strip(), str(wanted).encode())

    def test_a_process_that_was_missed_is_lowered_again(self):
        # macOS can pass over a process that is just then replacing itself with another program.
        real = os.setpriority
        for missed in (ProcessLookupError(3, "No such process"), None):
            with self.subTest(missed), subprocess.Popen(["sleep", "30"], start_new_session=True) as child:
                try:
                    wanted = os.getpriority(os.PRIO_PROCESS, 0) + 1
                    with mock.patch("os.setpriority", side_effect=[missed, mock.DEFAULT],
                                    wraps=real) as lower:
                        limits.lower_priority(child.pid, wanted)
                    self.assertEqual(lower.call_count, 2)
                    self.assertEqual(os.getpriority(os.PRIO_PROCESS, child.pid), wanted)
                finally:
                    child.kill()

    def test_a_process_that_ended_or_may_not_be_lowered_is_left_alone(self):
        nice = os.getpriority(os.PRIO_PROCESS, 0) + 1
        for why in (ProcessLookupError(3, "No such process"), PermissionError(1, "not permitted")):
            with self.subTest(why), mock.patch("os.setpriority", side_effect=why):
                began = time.monotonic()
                limits.lower_priority(2 ** 22 + 1, nice)  # no such process
                self.assertLess(time.monotonic() - began, 2)

    @unittest.skipUnless(os.path.exists("/proc/self/autogroup"), "no scheduler autogroups")
    def test_the_session_of_a_job_is_lowered_as_a_whole(self):
        # Lowering can take a moment when other processes are doing the same.
        log = self.run_job(["sh", "-c", "for i in $(seq 50); do grep -q 'nice 10' /proc/self/autogroup "
                            "&& break; sleep 0.1; done; cat /proc/self/autogroup"])[1]
        self.assertTrue(log.strip().endswith(b"nice 10"), log)


class TimeTests(JobCase):
    server_options = {"limits": Limits(max_timeout=1)}

    def test_the_owner_caps_the_time_of_a_job(self):
        for timeout in (None, 600):
            job, log = self.run_job(["sleep", str(30 + bool(timeout))], timeout=timeout)
            self.assertEqual(job["state"], "timeout")
            self.assertIn(b"allows a job at most 1 s", log)

    def test_timeout_note_starts_on_a_new_line(self):
        job, log = self.run_job(["sh", "-c", "printf 'epoch 1'; sleep 30"])
        self.assertEqual(job["state"], "timeout")
        self.assertEqual(log, b"epoch 1\nrunthere: stopped: the worker's owner allows a job at most 1 s\n")


class ShortTimeoutTests(JobCase):
    server_options = {"limits": Limits(max_timeout=600)}

    def test_a_shorter_time_of_the_client_is_its_own(self):
        job, log = self.run_job(["sleep", "30"], timeout=1)
        self.assertEqual((job["state"], log), ("timeout", b""))


class StuckProcessTests(JobCase):
    """A job that cannot be reaped after a kill must not hold its slot for ever."""

    def test_a_job_that_cannot_be_reaped_is_recorded_as_lost(self):
        release = threading.Event()
        self.addCleanup(release.set)
        original = subprocess.Popen.wait
        stuck_pid = []

        def stuck(process, timeout=None):
            # As for a process in uninterruptible sleep: it does not end until released.
            # Only the job's own process behaves so; helper programs the worker runs
            # (as it does on macOS) must still be waited for as usual.
            if process.pid in stuck_pid and not release.is_set():
                release.wait(timeout)
                if not release.is_set():
                    raise subprocess.TimeoutExpired(process.args, timeout)
            return original(process, timeout)

        patch = mock.patch.multiple(jobs, KILL_WAIT_SECONDS=0.5)
        patch.start()
        self.addCleanup(patch.stop)
        worker = self.worker()
        job = worker.submit(self.project, ["sleep", "30"]).job
        deadline = time.monotonic() + 30
        while not self.server.jobs.jobs[job["id"]].get("pid"):
            self.assertLess(time.monotonic(), deadline, "the job never started")
            time.sleep(0.02)
        stuck_pid.append(self.server.jobs.jobs[job["id"]]["pid"])
        with mock.patch.object(subprocess.Popen, "wait", stuck):
            worker.cancel(job["id"])
            job = self.wait(worker, job["id"], states={"lost"})
        self.assertEqual(job["state"], "lost")
        self.assertIn(b"could not be stopped", self.log(job))


class DiskTests(JobCase):
    server_options = {"limits": Limits(job_disk_mb=2, min_free_mb=1)}

    def setUp(self):
        super().setUp()
        for name in ("DISK_SECONDS", "FREE_SECONDS"):
            patch = mock.patch.object(jobs, name, 0.1)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_job_that_writes_too_much_is_stopped(self):
        code = "open('big', 'wb').write(b'x' * (4 << 20)); import time; time.sleep(30)"
        job, log = self.run_job([PYTHON, "-c", code])
        self.assertEqual(job["state"], "failed")
        self.assertIn(b"over the 2 MB", log)

    def workspace_job(self, worker, code):
        """One job in the computer's retained workspace: the same client, so the same folder."""
        job = worker.submit(self.project, [PYTHON, "-c", code], keep_workspace=True).job
        job = self.wait(worker, job["id"])
        return job, self.log(job)

    @unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
    def test_what_earlier_jobs_left_in_a_workspace_does_not_count(self):
        worker = self.worker()
        for name in ("one", "two"):  # each is under the limit, together they are over it
            job, log = self.workspace_job(
                worker, f"open('{name}', 'wb').write(b'x' * (3 << 19))")
            self.assertEqual(job["state"], "succeeded", log)
        # The workspace now holds more than the 2 MB limit; a job that adds nothing still runs.
        job, log = self.workspace_job(worker, "import os, time; time.sleep(1.5); "
                                              "print(sorted(os.listdir('.')))")
        self.assertEqual(job["state"], "succeeded", log)
        self.assertIn(b"'one'", log)  # it did run in the workspace the others filled

    @unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
    def test_a_job_in_a_workspace_is_stopped_for_what_it_adds(self):
        worker = self.worker()
        for name in ("one", "two"):
            self.workspace_job(worker, f"open('{name}', 'wb').write(b'x' * (3 << 19))")
        job, log = self.workspace_job(
            worker, "open('three', 'wb').write(b'x' * (4 << 20)); import time; time.sleep(30)")
        self.assertEqual(job["state"], "failed")
        self.assertIn(b"grew by", log)
        self.assertIn(b"over the 2 MB", log)

    def test_a_scan_of_the_folder_does_not_hold_up_a_cancel(self):
        scanning = threading.Event()

        def slow(top, seen_limit=10 ** 7, stop=lambda: False):
            scanning.set()
            deadline = time.monotonic() + 15
            while not stop() and time.monotonic() < deadline:
                time.sleep(0.02)
            return 0

        worker = self.worker()
        job = worker.submit(self.project, ["sleep", "30"]).job
        with mock.patch.object(limits, "folder_bytes", slow):
            self.assertTrue(scanning.wait(10), "the folder was never measured")
            began = time.monotonic()
            worker.cancel(job["id"])
            job = self.wait(worker, job["id"])
        self.assertEqual(job["state"], "cancelled")
        self.assertLess(time.monotonic() - began, 8)

    def test_a_scan_stops_when_asked_to(self):
        folder = self.root / "tree"
        folder.mkdir()
        for number in range(50):
            (folder / f"f{number}").write_bytes(b"x" * 10_000)
        calls = []

        def stop():
            calls.append(1)
            return True

        with mock.patch.object(limits, "SCAN_CHECK_ENTRIES", 10):
            partial = limits.folder_bytes(folder, stop=stop)
        self.assertEqual(len(calls), 1)
        self.assertLess(partial, limits.folder_bytes(folder))

    def test_a_stopped_job_that_exits_cleanly_has_not_succeeded(self):
        code = ("import signal, sys, time; signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); "
                "open('big', 'wb').write(b'x' * (4 << 20)); time.sleep(30)")
        job, log = self.run_job([PYTHON, "-c", code])
        self.assertIn(b"over the 2 MB", log)
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 125))
        # A worker of version 0.1.1 reports 0 here; the client must not take it for success.
        self.assertEqual(cli.exit_status("failed", 0), 125)

    def test_a_running_job_is_stopped_when_the_disk_fills(self):
        worker = self.worker()
        job = worker.submit(self.project, ["sleep", "30"]).job
        # "running" is shown before the command is started, and a full disk would then
        # keep it from starting. Wait for its process.
        deadline = time.monotonic() + 20
        while not self.server.jobs.jobs[job["id"]].get("pid"):
            self.assertLess(time.monotonic(), deadline, "the job never started")
            time.sleep(0.02)
        with mock.patch.object(limits, "free_bytes", return_value=1000):
            job = self.wait(worker, job["id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn(b"stopped: the worker's disk has less than 1 MB free", self.log(job))

    def test_no_job_starts_on_a_full_disk(self):
        with mock.patch.object(limits, "free_bytes", return_value=1000):
            job, log = self.run_job(["true"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 125))
        self.assertIn(b"not started", log)

    def test_the_size_of_a_folder(self):
        folder = self.root / "tree"
        (folder / "a").mkdir(parents=True)
        (folder / "a" / "one").write_bytes(b"x" * 100_000)
        os.link(folder / "a" / "one", folder / "two")
        (folder / "link").symlink_to("/usr")
        self.assertTrue(100_000 <= limits.folder_bytes(folder) < 200_000)


class BatteryTests(JobCase):
    def setUp(self):
        self.source = "mains"
        power = limits.Power(lambda: self.source)
        self.server_options = {"limits": Limits(allow_battery=False), "power": power}
        patch = mock.patch.object(limits, "BATTERY_SECONDS", 0)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_no_new_job_on_battery(self):
        worker = self.worker()
        self.source = "battery"
        with self.assertRaises(RunthereError) as caught:
            worker.submit(self.project, ["true"])
        self.assertEqual(caught.exception.kind, "busy")
        self.assertIn("on battery", str(caught.exception))
        data = check.detail(worker, "box", self.project)
        self.assertIn("on battery, takes no new jobs", check.render(data)[0])

    def test_a_waiting_job_starts_once_plugged_in(self):
        worker = self.worker()
        first = worker.submit(self.project, ["sleep", "1"]).job
        second = worker.submit(self.project, ["true"]).job
        self.wait(worker, first["id"], {"running"})
        self.source = "battery"
        self.assertEqual(self.wait(worker, first["id"])["state"], "succeeded")  # runs on
        time.sleep(0.6)
        self.assertEqual(worker.job(second["id"])["state"], "queued")
        self.source = "mains"
        self.assertEqual(self.wait(worker, second["id"])["state"], "succeeded")

    def test_allowed_by_the_owner_and_unknown_power_sources(self):
        def broken():
            raise OSError

        self.assertFalse(limits.Power(lambda: None).on_battery())
        self.assertFalse(limits.Power(broken).on_battery())


class ScopeTests(JobCase):
    server_options = {"limits": Limits(memory_mb=200, cpus=1.5)}

    def setUp(self):
        super().setUp()
        self.record = self.root / "scope-args"
        stand_in(self, f'echo "$@" >> {self.record}\n'
                       'while [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n')

    def test_a_job_is_started_inside_a_scope(self):
        job, log = self.run_job(["sh", "-c", "echo inside"])
        self.assertEqual((job["state"], log), ("succeeded", b"inside\n"))
        args = self.record.read_text()
        for part in ("--user --scope", "MemoryMax=200M", "MemorySwapMax=0", "CPUQuota=150%"):
            self.assertIn(part, args)

    def test_a_missing_command_is_still_said_to_be_missing(self):
        job, log = self.run_job(["no-such-program"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 127))
        self.assertIn(b"was not found on the worker", log)

    def test_a_project_script_is_found(self):
        script = self.project / "go.sh"
        script.write_text("#!/bin/sh\necho ran\n")
        script.chmod(0o755)
        self.assertEqual(self.run_job(["./go.sh"])[1], b"ran\n")

    def test_a_killed_job_is_told_about_the_memory_limit(self):
        log = self.run_job(["sh", "-c", "kill -9 $$"])[1]
        self.assertIn(b"limits it to 200 MB of memory", log)

    def test_without_systemd_run_the_job_does_not_run_unlimited(self):
        with mock.patch.object(limits, "find_systemd_run", return_value=None):
            job, log = self.run_job(["sh", "-c", "echo unlimited"])
        self.assertEqual(job["state"], "failed")
        self.assertNotIn(b"unlimited\n", log)


class EnforceTests(unittest.TestCase):
    both = Limits(memory_mb=100, cpus=2)

    def problem(self, script: str, wanted: Limits = both, platform: str = "linux",
                controllers: str = "memory cpu\n"):
        stand_in(self, script)
        cgroup = tempfile.TemporaryDirectory()
        self.addCleanup(cgroup.cleanup)
        (Path(cgroup.name) / "cgroup.controllers").write_text(controllers)
        with mock.patch.object(limits, "CGROUP_ROOT", Path(cgroup.name)):
            return limits.cannot_enforce(wanted, None, dict(os.environ), platform)

    def test_a_limit_that_is_applied(self):
        self.assertIsNone(self.problem("echo memory=104857600; echo 'cpu=200000 100000'\n"))

    def test_a_limit_that_systemd_ignores_is_not_pretended(self):
        said = self.problem("echo memory=104857600; echo cpu=\n")
        self.assertIn("does not apply it", said)
        self.assertIn("--max-cpus", said)
        self.assertNotIn("--max-memory-mb", said)
        self.assertIn("--max-memory-mb", self.problem("echo memory=max\n",
                                                      Limits(memory_mb=100)))

    def test_a_memory_controller_that_the_kernel_has_turned_off(self):
        said = self.problem("echo memory=; echo 'cpu=200000 100000'\n", controllers="cpu io\n")
        self.assertIn("kernel does not offer", said)
        self.assertIn("cgroup_enable=memory", said)
        self.assertNotIn("Delegate", said)
        self.assertIsNone(self.problem("echo memory=max; echo 'cpu=200000 100000'\n",
                                       Limits(cpus=2), controllers="cpu io\n"))

    def test_an_unreadable_controllers_file_leaves_it_to_the_probe(self):
        with mock.patch.object(Path, "read_text", side_effect=OSError("denied")):
            self.assertIsNone(self.problem("echo memory=104857600; echo 'cpu=200000 100000'\n"))

    def test_systemd_that_does_not_answer(self):
        said = self.problem("echo 'Failed to connect to bus' >&2; exit 1\n")
        self.assertIn("Failed to connect to bus", said)

    def test_other_systems(self):
        said = self.problem("exit 0\n", platform="darwin")
        self.assertIn("no way to hold a job", said)
        self.assertIn("--docker", said)

    def test_nothing_to_check(self):
        self.assertIsNone(limits.cannot_enforce(Limits(), None, {}, "darwin"))
        self.assertIsNone(limits.cannot_enforce(self.both, "image", {}, "darwin"))

    def test_serve_does_not_start_with_a_limit_that_would_not_hold(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"RUNTHERE_HOME": home}), \
                mock.patch.object(limits, "cannot_enforce", return_value="NOT HERE"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = cli.main(["serve", "--bind", "127.0.0.1", "--max-cpus", "1"])
        self.assertEqual(code, cli.EXIT_RUNTHERE_ERROR)
        self.assertIn("NOT HERE", err.getvalue())


class OptionTests(unittest.TestCase):
    def limits_of(self, *argv: str) -> Limits:
        return limits.from_args(cli.parse(["serve", *argv]))

    def test_what_serve_does_by_itself(self):
        self.assertEqual(self.limits_of(), Limits(allow_battery=False))
        self.assertEqual(limits.flags(self.limits_of()), [])
        self.assertIn("no new jobs on battery", self.limits_of().summary())

    def test_options_survive_being_written_out(self):
        argv = ["--max-log-mb", "0", "--nice", "0", "--max-timeout", "60", "--max-job-disk-mb",
                "5", "--min-free-mb", "0", "--max-memory-mb", "512", "--max-cpus", "0.5",
                "--max-processes", "300", "--allow-battery"]
        given = self.limits_of(*argv)
        self.assertEqual(limits.flags(given), argv)
        self.assertIn(" ".join(argv), cli.service_command(cli.parse(["serve", *argv])))

    def test_nonsense_is_refused(self):
        for argv in (["--nice", "20"], ["--nice", "-1"], ["--max-timeout", "0"],
                     ["--max-cpus", "0"], ["--max-cpus", "nan"], ["--max-log-mb", "-1"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(cli.UsageExit):
                    cli.parse(["serve", *argv])

    def test_docker_is_given_the_limits(self):
        self.assertEqual(limits.docker_flags(Limits(memory_mb=10, cpus=2, nice=10)),
                         ["--memory", "10m", "--memory-swap", "10m", "--cpus", "2",
                          "--cpu-shares", "110"])
        self.assertEqual(limits.docker_flags(Limits(nice=0)), [])
        self.assertEqual(limits.docker_flags(Limits(nice=0, processes=300)), ["--pids-limit", "300"])

    def test_a_container_may_not_start_processes_without_end_unless_the_owner_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            docker = Path(folder) / "docker"
            for said, asked, found in (("true", None, limits.CONTAINER_PROCESSES),
                                       ("", None, limits.CONTAINER_PROCESSES),
                                       ("false", None, None),  # Docker warns in every job then
                                       ("true", 0, 0), ("false", 300, 300)):
                with self.subTest(said=said, asked=asked):
                    docker.write_text(f"#!/bin/sh\n[ \"$1\" = info ] && echo {said}\n")
                    docker.chmod(0o755)
                    given = Limits(processes=asked)
                    self.assertEqual(limits.for_docker(given, str(docker)).processes, found)
            self.assertEqual(limits.for_docker(Limits(), str(docker) + "-gone").processes,
                             limits.CONTAINER_PROCESSES)
        self.assertIn("10000 processes a job", Limits(processes=10000).summary())
        self.assertNotIn("processes", Limits(processes=0).summary())

    def test_a_process_limit_needs_docker(self):
        problem = limits.cannot_enforce(Limits(processes=300), None, {})
        self.assertIn("--max-processes needs --docker", problem)
        self.assertIsNone(limits.cannot_enforce(Limits(processes=300), "img", {}))
        self.assertIsNone(limits.cannot_enforce(Limits(processes=0), None, {}))

    def test_the_service_keeps_the_limits(self):
        wanted = Limits(max_timeout=60, allow_battery=False)
        args = cli.parse(["service", "install", "--max-timeout", "60"])
        self.assertEqual(limits.given(args), {"max_timeout": 60})
        plan = service.Plan(Path("/h"), "0.0.0.0", 7722, 1, None, False, False, False, None,
                            None, "/usr/bin/python3", {}, 0, wanted)
        self.assertEqual(plan.serve_argv()[-2:], ["--max-timeout", "60"])


if __name__ == "__main__":
    unittest.main()
