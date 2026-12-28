"""`runthere check`: what each machine has, the link between them and the upload."""

import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import environment, free_port
from test_results_cli import ResultCommandCase
from workercase import WorkerCase

from runthere import RunthereError, __version__, check, limits, security, system
from runthere.server import WorkerServer

CLOSED_TOKEN = security.encode_token("127.0.0.1", 9, "00" * 32, "nobody-listens")


def script(path: Path, body: str) -> None:
    """An executable stand-in for a program."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class ToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.path = f"{self.bin}{os.pathsep}{os.environ['PATH']}"

    def test_versions_of_what_is_installed(self):
        script(self.bin / "gcc", "echo 'gcc (Ubuntu 12.1.0-2ubuntu1~22.04) 12.3.4'\n")
        script(self.bin / "go", "echo 'go version go1.21.3 linux/amd64'\n")
        script(self.bin / "java", "echo 'openjdk version \"17.0.9\" 2023-10-17' >&2\n")
        found, complete = system.tools({"PATH": self.path})
        self.assertTrue(complete)
        self.assertEqual((found["gcc"], found["go"], found["java"]), ("12.1.0", "1.21.3", "17.0.9"))
        self.assertRegex(found["python3"], r"^3\.\d+")
        self.assertIn(found["venv"], ("yes", "no"))

    def test_it_starts_in_an_empty_folder_with_no_input(self):
        script(self.bin / "make", 'echo "1.0.$(ls -A | wc -l | tr -d \' \')"; cat\n')
        found, _ = system.tools({"PATH": self.path})
        self.assertEqual(found["make"], "1.0.0")

    def test_a_python_package_is_read_without_importing_it(self):
        site = self.root / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(site)], check=True)
        packages = next(site.glob("lib/python*/site-packages"))
        (packages / "torch-9.8.7.dist-info").mkdir()
        (packages / "torch-9.8.7.dist-info" / "METADATA").write_text("Name: torch\nVersion: 9.8.7\n")
        marker = self.root / "imported"
        (packages / "torch.py").write_text(f"open({str(marker)!r}, 'w')\n")
        found, _ = system.tools({"PATH": f"{site / 'bin'}{os.pathsep}{os.environ['PATH']}"})
        self.assertEqual(found["torch"], "9.8.7")
        self.assertFalse(marker.exists())

    def test_what_was_found_before_a_timeout_is_kept(self):
        script(self.bin / "node", "echo v20.1.0\n")
        script(self.bin / "gcc", "sleep 30\n")
        started = time.monotonic()
        found, complete = system.tools({"PATH": self.path}, timeout=4)
        self.assertLess(time.monotonic() - started, 15)
        self.assertFalse(complete)
        self.assertEqual(found["node"], "20.1.0")
        self.assertNotIn("gcc", found)

    def test_only_known_keys_are_read(self):
        text = b"gcc=1.2\nPATH=/x\nnonsense\ncmake=\x1b[31m3.0\nmake=4.3"
        self.assertEqual(system.parse_tools(text), {"gcc": "1.2", "cmake": "[31m3.0"})


class WindowsToolTests(unittest.TestCase):
    def test_python_launcher_is_used_for_all_python_probes(self):
        def run(command, *, stdout, **kwargs):
            self.assertEqual(command[:2], ["py.exe", "-3"])
            if command[2:] == ["--version"]:
                stdout.write(b"Python 3.12.10\n")
            elif command[2:] == ["-I", "-c", system._PACKAGES]:
                stdout.write(b"numpy=2.0.1\n")
            else:
                self.assertEqual(command[2:], ["-I", "-c", "import ensurepip, venv"])
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(system.portable, "find_program",
                                  side_effect=lambda name, path: "py.exe" if name == "py" else None), \
                mock.patch.object(system.subprocess, "run", side_effect=run) as probe:
            found, complete = system._windows_tools({"PATH": folder}, folder, 10)

        self.assertTrue(complete)
        self.assertEqual(found, {"python3": "3.12.10", "venv": "yes", "numpy": "2.0.1"})
        self.assertEqual(probe.call_count, 3)


class MachineTests(unittest.TestCase):
    def test_macos_memory(self):
        text = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
                "Pages free:                               1000.\n"
                "Pages active:                             5000.\n"
                "Pages inactive:                           2000.\n"
                "Pages speculative:                         500.\n")
        self.assertEqual(system.parse_vm_stat(text), 3500 * 16384)
        self.assertIsNone(system.parse_vm_stat("nothing"))

    def test_linux_power(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def supply(name, **values):
                (root / name).mkdir(exist_ok=True)
                for key, value in values.items():
                    (root / name / key).write_text(f"{value}\n")

            self.assertEqual(system.power(root), {"source": None, "battery_percent": None})
            supply("mouse", type="Battery", scope="Device", capacity=5, status="Discharging")
            self.assertEqual(system.power(root), {"source": None, "battery_percent": None})
            supply("BAT0", type="Battery", capacity=40, status="Discharging")
            supply("AC", type="Mains", online=0)
            self.assertEqual(system.power(root), {"source": "battery", "battery_percent": 40})
            supply("AC", online=1)
            self.assertEqual(system.power(root), {"source": "mains", "battery_percent": 40})

    def test_macos_power(self):
        text = ("Now drawing from 'Battery Power'\n"
                " -InternalBattery-0 (id=1234567)\t85%; discharging; 3:50 remaining\n")
        self.assertEqual(system.parse_pmset(text), {"source": "battery", "battery_percent": 85})
        self.assertEqual(system.parse_pmset("Now drawing from 'AC Power'\n"),
                         {"source": "mains", "battery_percent": None})
        self.assertEqual(system.parse_pmset("Now drawing from 'UPS Power'\n"),
                         {"source": "battery", "battery_percent": None})


class EndpointTests(WorkerCase):
    def test_tools_run_in_the_jobs_environment(self):
        script(self.root / "bin" / "gcc",
               'if [ -z "$RUNTHERE_TEST_API_KEY" ]; then echo 1.0; else echo 6.6; fi\n')
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": path, "RUNTHERE_TEST_API_KEY": "secret"}):
            reply = self.worker().tools()
        self.assertEqual(reply["tools"]["gcc"], "1.0")
        self.assertTrue(reply["complete"])

    def test_echo_counts_and_caps(self):
        worker = self.worker()
        status, reply = self.post(worker, "/v1/echo", b"x" * (4 << 20))
        self.assertEqual((status, reply), (200, {"bytes": 4 << 20}))
        status, _ = self.post(worker, "/v1/echo", b"", {"Content-Length": str((8 << 20) + 1)})
        self.assertEqual(status, 413)
        worker.secret = "wrong"
        status, _ = self.post(worker, "/v1/echo", b"x")
        self.assertEqual(status, 401)

    def test_status_counts_running_and_queued(self):
        worker = self.worker()
        first = worker.submit(self.project, ["sleep", "30"]).job
        second = worker.submit(self.project, ["sleep", "31"]).job
        self.wait(worker, first["id"], ("running",))
        status = worker.status()
        self.assertEqual((status["running"], status["queued"]), (1, 1))
        self.assertGreater(status["disk_free_gb"], 0)
        self.assertEqual(set(status["power"]), {"source", "battery_percent"})
        for job in (second, first):
            worker.cancel(job["id"])


class LowDiskTests(WorkerCase):
    def test_a_worker_that_takes_no_job_for_lack_of_disk_is_not_called_free(self):
        worker = self.worker()
        self.assertIs(worker.status()["refusing_on_disk"], False)
        self.server.jobs.limits = limits.Limits(min_free_mb=10 ** 9)
        status = worker.status()
        self.assertIs(status["refusing_on_disk"], True)
        self.assertIn("low on disk", check._state(status))
        self.assertIn("1e+09 MB of disk kept free", check._limits(status))
        with self.assertRaisesRegex(RunthereError, r"disk space \(\d+ MB free, \d+ MB needed\)"):
            worker.submit(self.project, ["true"])

    def test_the_limits_listed(self):
        text = check._limits({"limits": limits.Limits(allow_battery=False).public()})
        self.assertEqual(text, "100 MB of output, 1024 MB of disk kept free, nice 10, "
                               "no new jobs on battery")


class DockerToolTests(WorkerCase):
    """The tools of the image jobs run in, with a stand-in for the docker command."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "docker.log"
        self.image = self.root / "image-id"
        self.image.write_text("sha256:one\n")
        script(self.root / "bin" / "docker", f"""
echo "$*" >> {self.log}
case "$1" in
  image) cat {self.image} 2>/dev/null || exit 1 ;;
  run) echo node=18.0.0 ;;
esac
""")
        self.server.jobs.docker = str(self.root / "bin" / "docker")
        self.server.jobs.docker_image = "img:latest"

    def calls(self, command):
        return [line for line in self.log.read_text().splitlines() if line.startswith(command)]

    def test_inside_the_image_once_per_image_and_never_pulling(self):
        worker = self.worker()
        for _ in range(2):
            reply = worker.tools()
            self.assertEqual(reply["tools"], {"node": "18.0.0"})
        self.assertEqual(len(self.calls("run ")), 1)
        run = self.calls("run ")[0]
        for expected in ("--pull never", "--network none", "--rm", "--cap-drop ALL", "sha256:one"):
            self.assertIn(expected, run)
        self.image.write_text("sha256:two\n")
        worker.tools()
        self.assertEqual(len(self.calls("run ")), 2)
        self.assertEqual(self.calls("pull"), [])

    def test_a_failed_run_is_not_remembered(self):
        docker = self.root / "bin" / "docker"
        works = docker.read_text()
        docker.write_text(works.replace("echo node=18.0.0", "exit 125"))
        worker = self.worker()
        self.assertEqual(worker.tools()["tools"], {})
        docker.write_text(works)
        self.assertEqual(worker.tools()["tools"], {"node": "18.0.0"})

    def test_an_image_that_is_not_here_is_not_fetched(self):
        self.image.unlink()
        reply = self.worker().tools()
        self.assertEqual(reply["tools"], {})
        self.assertIn("not on this machine", reply["note"])
        self.assertEqual(self.calls("run") + self.calls("pull"), [])


class CheckCommandTests(ResultCommandCase):
    def check(self, *args, **kwargs):
        return json.loads(self.ok("check", "--json", *args, **kwargs))["data"]

    def test_outdated_agent_skills_are_reported_without_rewriting(self):
        self.assertNotIn("outdated_skills", self.check())
        self.ok("agent", "install")
        self.ok("agent", "install", "--project")
        self.assertNotIn("outdated_skills", self.check())

        user_skill = self.user_home / ".agents" / "skills" / "runthere" / "SKILL.md"
        project_skill = self.project / ".agents" / "skills" / "runthere" / "SKILL.md"
        project_skill.write_bytes(project_skill.read_bytes().replace(b"\n", b"\r\n"))
        self.assertNotIn("outdated_skills", self.check())

        user_skill.write_text("old user skill")
        project_skill.write_text("old project skill")
        result = self.cli("check", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is out of date; run runthere agent install", result.stderr)
        self.assertIn("is out of date; run runthere agent install --project", result.stderr)
        self.assertEqual(json.loads(result.stdout)["data"]["outdated_skills"], [
            {"path": str(user_skill), "command": "runthere agent install"},
            {"path": str(project_skill), "command": "runthere agent install --project"},
        ])
        self.assertEqual(user_skill.read_text(), "old user skill")
        self.assertEqual(project_skill.read_text(), "old project skill")

    def test_the_report(self):
        self.server.keep_days = 2.5
        (self.project / "data").write_bytes(os.urandom(3 << 20))
        text = self.ok("check")
        for expected in ("worker 'box'", "here", "there", "CPU", "memory", "disk", "python3",
                         "link:", "project:", "3.0 MB not yet on the worker"):
            self.assertIn(expected, text)
        self.assertIn("CPU", self.ok("status"))
        self.assertIn("2.5 days", text)

        data = self.check()
        self.assertEqual(data["there"]["name"], "box")
        self.assertEqual(data["there"]["slots"], 1)
        self.assertEqual(data["there"]["keep_days"], 2.5)
        del data["there"]["keep_days"]
        self.assertNotIn("2.5 days", "\n".join(check.render(data)))
        for side in (data["here"], data["there"]):
            self.assertIn("python3", side["tools"])
            self.assertGreater(side["disk_free_gb"], 0)
        self.assertGreater(data["link"]["mb_per_s"], 0)
        self.assertEqual(data["project"], {"files": 1, "bytes": 3 << 20, "upload_bytes": 3 << 20})
        self.assertEqual(list(self.server.jobs.jobs), [])  # a dry run makes no job

        self.ok("run", "--", "true")
        self.assertEqual(self.check()["project"]["upload_bytes"], 0)

    def test_versions_are_reported_and_mismatches_warn(self):
        with mock.patch("runthere.server.__version__", "0.1.1"):
            text = self.ok("check")
            data = self.check()
        self.assertEqual(data["here"]["version"], __version__)
        self.assertEqual(data["there"]["version"], "0.1.1")
        self.assertIn(f"version {__version__}", text)
        self.assertIn("runthere versions differ", text)

    def test_the_warning_says_which_side_to_upgrade(self):
        for version, said in (("0.0.9", "The worker is older: upgrade runthere there, then "
                                        "restart `runthere serve`"),
                              ("999.0", "This computer is older: upgrade runthere here")):
            with self.subTest(version), mock.patch("runthere.server.__version__", version):
                text = self.ok("check")
            self.assertIn(said, text)
            self.assertIn("getting-started.md#update", text)

    def test_worker_without_a_version_is_shown_as_unknown(self):
        with mock.patch("runthere.server.__version__", None):
            text = self.ok("check")
            data = self.check()
        self.assertIsNone(data["there"]["version"])
        self.assertIn("unknown", text)
        self.assertNotIn("versions differ", text)

    def test_no_project_in_a_home_directory(self):
        (self.user_home / "private").write_text("x")
        data = self.check(cwd=self.user_home)
        self.assertIsNone(data["project"])
        self.assertIn("project: not looked at", self.ok("check", cwd=self.user_home))

    def test_no_worker(self):
        result = self.cli("check", env={"RUNTHERE_HOME": str(self.root / "empty")})
        self.assertEqual(result.returncode, 125)
        self.assertIn("runthere pair", result.stderr)

    def test_the_address_override_does_not_apply_to_a_named_worker(self):
        closed = {"RUNTHERE_ADDRESS": "127.0.0.1:9"}
        self.assertEqual(self.cli("check", env=closed).returncode, 125)
        self.ok("check", "--host", "box", env=closed)
        self.ok("jobs", "--host", "box", env=closed)


class OverviewTests(ResultCommandCase):
    def setUp(self):
        super().setUp()
        (self.root / "server2").mkdir()
        self.second = WorkerServer(("127.0.0.1", 0), self.root / "server2", max_upload_mb=8)
        threading.Thread(target=self.second.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.second.server_close)
        self.addCleanup(self.second.shutdown)
        self.login("gpu", self.second)

    def sleeper(self, name="asleep"):
        hosts = self.root / "home" / "hosts.json"
        config = json.loads(hosts.read_text())
        config["hosts"][name] = {"token": CLOSED_TOKEN}
        hosts.write_text(json.dumps(config))

    def test_shared_auth_failure_keeps_its_kind_in_json(self):
        for server in (self.server, self.second):
            for token_id in server.auth.list_tokens():
                server.auth.revoke(token_id)
        result = self.cli("check", "--json")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertEqual(json.loads(result.stdout)["error"]["type"], "auth")

    def test_every_worker_and_this_machine(self):
        self.second.keep_days = 0
        self.sleeper()
        job = self.ok("run", "--host", "gpu", "-d", "--", "sleep", "30").strip()
        text = self.ok("check")
        self.assertRegex(text, r"\* box +free \(0 running, 0 queued\)")
        self.assertRegex(text, r"gpu +busy \(1 running, 0 queued\)")
        self.assertRegex(text, r"asleep +unreachable")
        self.assertRegex(text, r"(?m)^ +here ")
        self.assertIn("runthere check --host NAME", text)
        self.assertIn("as soon as they finish", text)
        self.assertNotIn("link:", text)

        data = json.loads(self.ok("check", "--json"))["data"]
        workers = {w["name"]: w for w in data["workers"]}
        self.assertEqual([workers[n]["reachable"] for n in ("box", "gpu", "asleep")],
                         [True, True, False])
        self.assertEqual([workers[n]["default"] for n in ("box", "gpu")], [True, False])
        self.assertEqual(workers["gpu"]["running"], 1)
        self.assertEqual(workers["gpu"]["keep_days"], 0)
        self.assertTrue(workers["asleep"]["error"])
        self.assertIn("cpus", workers["box"])
        self.assertIn("cpus", data["here"])

        self.assertIn("worker 'gpu'", self.ok("check", "--host", "gpu"))
        self.ok("cancel", job)

    def test_versions_and_mismatch_warning_in_overview(self):
        with mock.patch("runthere.server.__version__", "0.1.1"):
            text = self.ok("check")
            data = json.loads(self.ok("check", "--json"))["data"]
        workers = {worker["name"]: worker for worker in data["workers"]}
        self.assertEqual(data["here"]["version"], __version__)
        self.assertEqual(workers["box"]["version"], "0.1.1")
        self.assertEqual(workers["gpu"]["version"], "0.1.1")
        self.assertIn(f"runthere {__version__}", text)
        self.assertIn("runthere 0.1.1", text)
        self.assertGreaterEqual(text.count("runthere versions differ"), 2)

    def test_it_fails_only_if_none_answers(self):
        hosts = self.root / "home" / "hosts.json"
        config = json.loads(hosts.read_text())
        for name in ("box", "gpu"):
            config["hosts"][name] = {"token": CLOSED_TOKEN}
        hosts.write_text(json.dumps(config))
        result = self.cli("check")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn("unreachable", result.stdout)


class TunnelTextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        # Stands in for ssh: it prints a marker and its arguments, and connects to nothing.
        script(self.root / "bin" / "ssh",
               "echo ssh-started >&2\nfor word in \"$@\"; do echo \"$word\"; done\n")
        self.path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"

    def tunnel(self, *args, path=None):
        return subprocess.run(
            [sys.executable, "-m", "runthere", "tunnel", "me@server", *args],
            env=environment(self.home, PATH=path or self.path), capture_output=True, text=True,
            timeout=30,
        )

    def served(self, port):
        """What `serve` leaves behind once it has listened on `port`."""
        (self.home / "server").mkdir(parents=True, exist_ok=True)
        (self.home / "server" / "listen.json").write_text(
            json.dumps({"bind": "127.0.0.1", "port": port}))

    def forwarded(self, result):
        """The address pair that ssh was asked to forward."""
        self.assertEqual(result.returncode, 0, result.stderr)
        words = result.stdout.splitlines()
        return words[words.index("-R") + 1]

    def test_it_says_that_a_second_worker_needs_another_port(self):
        result = self.tunnel("--port", "7723")
        self.assertEqual(result.returncode, 0, result.stderr)
        before = result.stderr.split("ssh-started")[0]
        self.assertIn("runthere pair --ip 127.0.0.1 --port 7723", before)
        self.assertIn("needs a different port", before)

    def test_what_ssh_is_asked_to_do(self):
        result = self.tunnel("--port", "7723")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
            "-R", "127.0.0.1:7723:127.0.0.1:7723", "--", "me@server"])

    def test_without_ssh_it_only_says_that_ssh_is_missing(self):
        empty = self.root / "empty"
        empty.mkdir()
        result = self.tunnel(path=str(empty))
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn("needs the ssh command, which is not installed", result.stderr)
        self.assertNotIn("Forwarding", result.stderr)
        self.assertNotIn("runthere pair", result.stderr)

    def test_the_port_is_the_one_serve_used(self):
        port = free_port()
        self.served(port)
        result = self.tunnel()
        self.assertEqual(self.forwarded(result), f"127.0.0.1:{port}:127.0.0.1:{port}")
        self.assertIn(f"runthere pair --ip 127.0.0.1 --port {port}", result.stderr)

    def test_a_port_that_is_given_wins(self):
        self.served(free_port())
        self.assertEqual(self.forwarded(self.tunnel("--port", "7723")),
                         "127.0.0.1:7723:127.0.0.1:7723")

    def test_the_port_is_7722_if_serve_has_not_run(self):
        self.assertEqual(self.forwarded(self.tunnel()), "127.0.0.1:7722:127.0.0.1:7722")

    def test_it_warns_but_starts_if_nothing_answers(self):
        port = free_port()
        result = self.tunnel("--port", str(port))
        self.forwarded(result)
        self.assertIn(f"nothing answers on 127.0.0.1 port {port}",
                      result.stderr.split("ssh-started")[0])

    def test_it_does_not_warn_if_something_answers(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            result = self.tunnel("--port", str(listener.getsockname()[1]))
        self.forwarded(result)
        self.assertNotIn("warning", result.stderr)


class BothRolesTests(unittest.TestCase):
    def test_one_machine_as_worker_and_client(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "project"
            project.mkdir()
            (project / "data").write_text("here\n")
            env = environment(root / "runthere-home", HOME=str(root))
            port = str(free_port())
            log = root / "serve.log"
            with open(log, "w") as out:
                server = subprocess.Popen(
                    [sys.executable, "-m", "runthere", "serve", "--bind", "127.0.0.1",
                     "--port", port, "--no-code", "--no-keep-awake", "--allow-battery"],
                    env=env, stdout=out, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 20
                while "Waiting for jobs" not in log.read_text():
                    self.assertLess(time.monotonic(), deadline, log.read_text())
                    time.sleep(0.05)

                def cli(*args, stdin=""):
                    result = subprocess.run(
                        [sys.executable, "-m", "runthere", *args], cwd=project, env=env,
                        input=stdin, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    return result.stdout

                cli("login", stdin=cli("new-token", "--ip", "127.0.0.1"))
                # Saved under the machine's own name, not the name of a command.
                self.assertIn(socket.gethostname(), cli("hosts"))
                self.assertEqual(cli("run", "--", "cat", "data"), "here\n")
                self.assertIn("worker", cli("check"))
                cli("run", "--changed", "--", "sh", "-c", "echo made > made")
                self.assertEqual((project / "made").read_text(), "made\n")
            finally:
                server.terminate()
                server.wait(30)


class ToolListAgreementTests(unittest.TestCase):
    def test_tool_lists_across_shell_and_python_agree(self):
        import ast
        import re
        from runthere import system

        script = system.TOOLS_SCRIPT.read_text(encoding="utf-8")
        shell_reports = re.findall(r"(?m)^\s*report\s+(\S+)\s+", script)
        self.assertIn("venv=yes", script)
        self.assertIn("venv=no", script)

        shell_pkg_match = re.search(r"for name in (\([^)]+\)):", script)
        self.assertIsNotNone(shell_pkg_match, "package tuple missing from tools.sh")
        shell_packages = ast.literal_eval(shell_pkg_match[1])

        win_pkg_match = re.search(r"for name in (\([^)]+\)):", system._PACKAGES)
        self.assertIsNotNone(win_pkg_match, "package tuple missing from _PACKAGES")
        win_packages = ast.literal_eval(win_pkg_match[1])

        self.assertEqual(set(shell_packages), set(win_packages))

        shell_all = set(shell_reports) | {"venv"} | set(shell_packages)
        self.assertEqual(set(system.TOOL_NAMES), shell_all)

        # python3 and venv are handled separately on Windows.
        win_all = {"python3", "venv"} | set(win_packages) | {name for name, _ in system._WINDOWS_TOOLS}
        self.assertEqual(set(system.TOOL_NAMES), win_all)


class ExtraToolsTests(unittest.TestCase):
    def test_parse_tools_accepts_git_uv_and_ffmpeg(self):
        from runthere import system

        parsed = system.parse_tools(b"git=2.47.1\nuv=0.6.10\nffmpeg=7.1\n")
        self.assertEqual(parsed, {"git": "2.47.1", "uv": "0.6.10", "ffmpeg": "7.1"})
        found, complete = system.tools()
        self.assertTrue(complete)
        self.assertIn("git", found)


if __name__ == "__main__":
    unittest.main()
