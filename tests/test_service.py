"""`runthere service`, against fake systemctl, loginctl, launchctl and ssh.

Nothing here reaches the real service manager: PATH holds only the fakes, and every
program run is checked to lie inside the temporary directory. Loopback only.
"""

import argparse
import contextlib
import io
import json
import os
import plistlib
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, cli, service
from runthere import limits as bounds
from helpers import free_port

# One program that stands in for all of them, told apart by the name it is run as.
FAKE = r'''
import fcntl, json, os, plistlib, signal, subprocess, sys, time
from pathlib import Path

root = Path(__file__).resolve().parent.parent
state_file = root / "state.json"
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with open(root / "calls.jsonl", "a") as log:
    log.write(json.dumps([name, *args]) + "\n")
state = json.loads(state_file.read_text())

def save():
    state_file.write_text(json.dumps(state))

HOLDER = """
import fcntl, json, os, sys, time
server = sys.argv[1]
os.makedirs(server, exist_ok=True)
lock = open(server + '/serve.lock', 'a')
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
with open(server + '/listen.tmp', 'w') as handle:
    json.dump({'bind': sys.argv[2], 'port': int(sys.argv[3])}, handle)
os.replace(server + '/listen.tmp', server + '/listen.json')
print('ready', flush=True)
time.sleep(60)
"""

def run_worker(argv, server):
    bind, port = argv[argv.index("--bind") + 1], argv[argv.index("--port") + 1]
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, server, bind, port],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    holder.stdout.readline()
    state["holder"] = holder.pid

def stop_worker():
    pid = state.pop("holder", None)
    if pid:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        lock = open(state["server"] + "/serve.lock", "a")
        fcntl.flock(lock, fcntl.LOCK_EX)  # wait until it is really gone

def start(unit, argv):
    if unit in state["crash"]:
        state["active"][unit] = False
        return
    if "serve" in argv:
        run_worker(argv, state["server"])
    state["active"][unit] = True

if name == "python3":
    sys.exit(state["python_exit"])

if name == "journalctl":
    print("runthere: cannot listen on \x1b[31mthat port")

if name == "ssh":
    if "true" in args:
        agent = "SSH_AUTH_SOCK" in os.environ
        if state["ssh"] == "fail" or (state["ssh"] == "agent-only" and not agent):
            sys.stderr.write("Permission denied (publickey).\n")
            sys.exit(255)

if name == "loginctl":
    if args[0] == "show-user":
        print("Linger=" + ("yes" if state["linger"] else "no"))
    elif args[0] == "enable-linger":
        if state["linger_denied"]:
            sys.stderr.write("Access denied\n")
            sys.exit(1)
        state["linger"] = True
        save()
    elif args[0] == "disable-linger":
        state["linger"] = False
        save()

if name == "systemctl":
    verb = args[1]
    unit = args[2] if len(args) > 2 else None
    config = state.get("manager_config", os.environ["XDG_CONFIG_HOME"])
    units = Path(config) / "systemd" / "user"
    if state["no_manager"]:
        sys.stderr.write("Failed to connect to bus\n")
        sys.exit(1)
    if verb == "show-environment":
        print("XDG_CONFIG_HOME=" + state.get("manager_config", os.environ["XDG_CONFIG_HOME"]))
    if verb == "is-active":
        print("active" if state["active"].get(unit) else "inactive")
        sys.exit(0 if state["active"].get(unit) else 3)
    if verb == "is-enabled":
        sys.exit(0 if unit in state["enabled"] else 1)
    if verb == "enable":
        assert (units / unit).is_file(), "no unit file"
        state["enabled"] = sorted({*state["enabled"], unit})
    if verb == "disable":
        state["enabled"] = [u for u in state["enabled"] if u != unit]
    if verb in ("restart", "start"):
        text = (units / unit).read_text()
        line = next(l for l in text.splitlines() if l.startswith("ExecStart="))
        if '"serve"' in line:
            stop_worker()
        start(unit, [word.strip('"') for word in line.split()])
    if verb == "stop":
        if unit == "runthere.service":
            stop_worker()
        state["active"][unit] = False
    save()

if name == "launchctl":
    verb, target = args[0], args[1]
    if state["no_manager"]:
        sys.exit(125)
    label = target.split("/")[-1]
    if verb == "print" and target.count("/") == 2:
        if label not in state["active"]:
            sys.exit(113)
        print(label + " = {\n\tstate = " + ("running" if state["active"][label] else "waiting") + "\n}")
    if verb == "bootstrap":
        data = plistlib.loads(Path(args[2]).read_bytes())
        state["active"][data["Label"]] = False
        start(data["Label"], data["ProgramArguments"])
    if verb == "bootout":
        if label == "runthere.worker":
            stop_worker()
        state["active"].pop(label, None)
    save()
'''

SECRETS = {
    "AWS_SECRET_ACCESS_KEY": "sk-aws-value", "OPENAI_API_KEY": "sk-openai-value",
    "RUNTHERE_TOKEN": "rt_token-value", "CONDA_TOKEN": "conda-token-value",
    "NVIDIA_API_KEY": "nv-key-value", "GITHUB_TOKEN": "gh-value", "DB_PASSWORD": "pw-value",
}


def calls_to(calls, *start):
    return [call for call in calls if call[:len(start)] == list(start)]


class ServiceCase(unittest.TestCase):
    platform = "linux"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.rt = self.root / "rt"
        self.server = self.rt / "server"
        self.config = self.root / "config"
        self.bin = self.root / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        (self.root / "fake.py").write_text(FAKE)
        for name in ("systemctl", "loginctl", "launchctl", "ssh", "journalctl", "docker", "python3"):
            path = self.bin / name
            path.write_text(f"#!{sys.executable} -I\n{FAKE}")
            path.chmod(0o755)
        self.state(server=str(self.server), active={}, enabled=[], linger=False,
                   linger_denied=False, crash=[], ssh="ok", no_manager=False, python_exit=0)
        self.addCleanup(self.kill_holder)

        self.environ = {
            "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.config),
            "RUNTHERE_HOME": str(self.rt), "PATH": str(self.bin), "USER": "someone",
            "LOGNAME": "someone", "XDG_RUNTIME_DIR": str(self.root / "run"),
            "LANG": "C.UTF-8", "CONDA_PREFIX": "/opt/conda", "SHLVL": "1", **SECRETS,
        }
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.config),
            "RUNTHERE_HOME": str(self.rt),
        })
        patch.start()
        self.addCleanup(patch.stop)

        self.said, self.asked, self.answer = [], [], "yes"
        self.port = free_port()
        # Other test files bind ports at the same time, so whether this one is still free
        # is looked at only where a test about busy ports sets `probe_ports`.
        self.probe_ports, probe = False, service._port_problem
        patch = mock.patch.object(service, "_port_problem",
                                  lambda *where: probe(*where) if self.probe_ports else None)
        patch.start()
        self.addCleanup(patch.stop)
        self.host = service.Host(
            platform=self.platform, environ=self.environ, executable=str(self.bin / "python3"),
            uid=4242, run=self.guarded_run, interactive=lambda: True, ask=self.ask,
            say=lambda text="": self.said.append(text), sleep=lambda seconds: None,
            addresses=lambda: ["192.0.2.5"],
        )

    def guarded_run(self, argv, *, env, **options):
        found = shutil.which(argv[0], path=env.get("PATH", ""))
        assert found is None or found.startswith(str(self.root)), f"real program: {found}"
        return service.run_program(argv, env=env, **options)

    def ask(self, prompt):
        self.asked.append(prompt)
        return self.answer

    def homebrew(self, version: str = "0.1.0") -> Path:
        """Run from a keg in a fake Homebrew Cellar. Returns the path through `opt`."""
        brew = self.root / "brew"
        keg = brew / "Cellar" / "runthere" / version / "libexec" / "bin"
        keg.mkdir(parents=True)
        (keg / "python3").symlink_to(self.bin / "python3")
        linked = brew / "opt" / "runthere"
        linked.parent.mkdir(exist_ok=True)
        if linked.is_symlink():
            linked.unlink()
        linked.symlink_to(Path("..", "Cellar", "runthere", version))
        self.host.executable = str(keg / "python3")
        return linked / "libexec" / "bin" / "python3"

    def state(self, **changes) -> dict:
        path = self.root / "state.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        state.update(changes)
        path.write_text(json.dumps(state))
        return state

    def kill_holder(self):
        pid = self.state().get("holder")
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def calls(self) -> list:
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def forget_calls(self):
        (self.root / "calls.jsonl").unlink(missing_ok=True)

    def install(self, **options) -> int:
        options.setdefault("port", self.port)
        return service.install(service.Options(**options), self.host)

    def text(self) -> str:
        return "\n".join(self.said)

    def tree(self) -> dict:
        """Every file and folder the code under test could have made."""
        found = {}
        for base in (self.home, self.rt, self.config):
            for path in [base, *base.rglob("*")]:
                if path.exists():
                    found[str(path)] = path.read_bytes() if path.is_file() else None
        return found

    def assert_refused(self, message: str, **options):
        before = self.tree()
        self.forget_calls()
        with self.assertRaisesRegex(RunthereError, message):
            self.install(**options)
        self.assertEqual(self.tree(), before)
        self.assert_nothing_changed_outside()

    def assert_nothing_changed_outside(self):
        changing = {"enable", "restart", "start", "stop", "disable", "daemon-reload",
                    "enable-linger", "disable-linger", "bootstrap", "bootout"}
        self.assertEqual([c for c in self.calls() if changing & set(c)], [])


class LinuxTests(ServiceCase):
    def test_localhost_install_explains_where_to_pair(self):
        self.assertEqual(self.install(bind="localhost"), 0)
        text = "\n".join(self.said)
        self.assertIn("pair from this computer: runthere pair --ip localhost", text)
        self.assertNotIn("Then on the other machine", text)

    def unit(self, name="runthere.service") -> Path:
        return self.config / "systemd" / "user" / name

    def lines(self, name="runthere.service") -> list:
        return self.unit(name).read_text().splitlines()

    def test_install_writes_the_unit_and_starts_it(self):
        self.assertEqual(self.install(), 0)
        python = self.bin / "python3"
        lines = self.lines()
        self.assertIn(f'ExecStart="{python}" "-m" "runthere" "serve" "--no-code" "--bind" '
                      f'"0.0.0.0" "--port" "{self.port}"', lines)
        for setting in ("StartLimitIntervalSec=300", "StartLimitBurst=5", "Restart=on-failure",
                        "RestartSec=10", "KillMode=mixed", "TimeoutStopSec=30",
                        "OOMPolicy=continue", "WantedBy=default.target",
                        f"WorkingDirectory={self.server}",
                        f'Environment="RUNTHERE_HOME={self.rt}"',
                        'Environment="CONDA_PREFIX=/opt/conda"',
                        f'Environment="PATH={self.bin}"'):
            self.assertIn(setting, lines)
        self.assertLess(lines.index("StartLimitBurst=5"), lines.index("[Service]"))
        self.assertEqual(stat.S_IMODE(self.unit().stat().st_mode), 0o600)
        self.assertFalse(self.unit("runthere-tunnel.service").exists())

        self.assertEqual([c for c in self.calls() if c[0] in ("systemctl", "loginctl")], [
            ["systemctl", "--user", "show-environment"],
            ["loginctl", "show-user", "-p", "Linger", "4242"],
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "runthere.service"],
            ["systemctl", "--user", "reset-failed", "runthere.service"],
            ["systemctl", "--user", "restart", "runthere.service"],
            *[["systemctl", "--user", "is-active", "runthere.service"]] * 6,
        ])
        self.assertIn(["python3", "-m", "runthere", "--version"], self.calls())
        self.assertEqual(calls_to(self.calls(), "ssh"), [])

        record = json.loads((self.server / "service.json").read_text())
        self.assertEqual((record["port"], record["linger_enabled_by_tool"]), (self.port, False))
        self.assertEqual(self.asked, ["Type yes to install: "])
        text = self.text()
        for part in (str(self.unit()), "when you log in", f"0.0.0.0 port {self.port}",
                     "192.0.2.5", "0 token(s)", "as 4242", "runthere service remove",
                     "stops when you log out", "starts again when you next log in",
                     "closing the lid", "systemctl --user stop runthere.service",
                     "runthere code", f"runthere pair --ip 192.0.2.5 --port {self.port}"):
            self.assertIn(part, text)

    def test_a_homebrew_python_is_recorded_through_opt_and_survives_an_upgrade(self):
        python = self.homebrew("0.1.0")
        self.assertEqual(self.install(), 0, self.text())
        self.assertIn(f'ExecStart="{python}" "-m" "runthere"', self.unit().read_text())
        record = json.loads((self.server / "service.json").read_text())
        self.assertEqual(record["python"], str(python))

        shutil.rmtree(self.root / "brew" / "Cellar" / "runthere" / "0.1.0")
        self.homebrew("0.2.0")  # what `brew upgrade` leaves behind
        self.assertTrue(python.exists())
        self.assertEqual(service.gather_status(self.host)["problems"], [])

    def test_a_cellar_python_without_an_opt_link_is_recorded_as_it_is(self):
        self.homebrew()
        (self.root / "brew" / "opt" / "runthere").unlink()
        self.assertEqual(self.install(), 0, self.text())
        self.assertIn(f'ExecStart="{self.host.executable}" ', self.unit().read_text())

    def test_the_unit_goes_where_the_manager_looks(self):
        # A shell can export XDG_CONFIG_HOME (or sshd can, from /etc/environment) while
        # the user's systemd manager was started without it, or with another.
        managed = self.root / "managed config"
        self.state(manager_config=str(managed))
        self.assertEqual(self.install(), 0, self.text())
        self.assertTrue((managed / "systemd" / "user" / "runthere.service").is_file())
        self.assertFalse((self.config / "systemd").exists())

    def test_wsl_is_warned_about_before_the_question(self):
        self.host.release = "6.6.87.2-microsoft-standard-WSL2"
        self.assertEqual(self.install(), 0, self.text())
        self.assertIn("Keep a WSL window open", self.text())

    def test_every_option_reaches_serve(self):
        self.install(bind="127.0.0.1", slots=3, docker="python:3.12-slim", docker_gpus=True,
                     stay_awake=True)
        line = next(l for l in self.lines() if l.startswith("ExecStart="))
        self.assertTrue(line.endswith(
            f'"serve" "--no-code" "--bind" "127.0.0.1" "--port" "{self.port}" "--slots" "3" '
            '"--docker" "python:3.12-slim" "--docker-gpus" "--stay-awake"'), line)
        self.assertIn("in the Docker image python:3.12-slim", self.text())

    def test_docker_host_is_carried_only_with_docker(self):
        from runthere import jobs as jobs_module

        self.environ["DOCKER_HOST"] = "unix:///elsewhere.sock"
        self.install(docker="img")
        self.assertIn("DOCKER_HOST=unix:///elsewhere.sock", self.unit().read_text())
        self.assertIn("DOCKER_HOST", self.text())
        self.assertNotIn("is not carried", self.text())

        with mock.patch.dict(os.environ, {"DOCKER_HOST": "unix:///elsewhere.sock"}):
            self.assertNotIn("DOCKER_HOST", jobs_module.job_environment())

    def test_docker_host_is_not_carried_without_docker(self):
        self.environ["DOCKER_HOST"] = "unix:///elsewhere.sock"
        self.install()
        self.assertNotIn("DOCKER_HOST", self.unit().read_text())
        self.assertNotIn("DOCKER_HOST", self.text())

    def test_port_and_bind_default_to_what_serve_last_used(self):
        self.server.mkdir(parents=True)
        (self.server / "listen.json").write_text(json.dumps({"bind": "127.0.0.1", "port": self.port}))
        service.install(service.Options(yes=True), self.host)
        line = next(l for l in self.lines() if l.startswith("ExecStart="))
        self.assertIn(f'"--bind" "127.0.0.1" "--port" "{self.port}"', line)

    def test_summary_counts_live_tokens_and_an_open_code(self):
        self.server.mkdir(parents=True)
        later, earlier = time.time() + 600, time.time() - 600
        (self.server / "tokens.json").write_text(json.dumps({
            "a": {"hash": "x", "expires": later}, "b": {"hash": "x", "expires": None},
            "c": {"hash": "x", "expires": earlier}}))
        (self.server / "pairing.json").write_text(json.dumps({"expires": later}))
        self.install()
        self.assertIn("2 token(s) can run commands here now", self.text())
        self.assertIn("a code is open now", self.text())

    def test_escaping(self):
        odd = '/opt/a b/100%/$HOME/say "x"/back\\slash'
        self.environ["PATH"] = f"{self.bin}{os.pathsep}{odd}"
        self.install()
        self.assertIn(f'Environment="PATH={self.bin}:/opt/a b/100%%/$HOME/say \\"x\\"/back\\\\slash"',
                      self.lines())
        self.assertEqual(service.unit_quote("5% $x", command_line=True), '"5%% $$x"')
        self.assertEqual(service.exec_line(["/a b/$p/100%/py", "$X", "c d"]),
                         'ExecStart="/a b/$p/100%%/py" "$$X" "c d"')

    def test_control_characters_are_refused(self):
        for bad in ("/bin\nExecStartPre=/bin/false", "/bin\x1b[2J", "/bin\tx",
                    "/bin\udcff"):
            self.environ["LD_LIBRARY_PATH"] = bad
            self.assert_refused("LD_LIBRARY_PATH contains a newline")
        del self.environ["LD_LIBRARY_PATH"]
        with self.assertRaisesRegex(RunthereError, "control character"):
            service._check_text("a\0b", "it")  # no real environment holds a NUL
        self.environ["RUNTHERE_HOME"] = f"{self.rt}\nx"
        self.assert_refused("RUNTHERE_HOME contains a newline")

    def test_no_secret_reaches_a_file_or_the_screen(self):
        self.install(tunnel="me@server.example")
        written = b"".join(content for content in self.tree().values() if content)
        for name, value in SECRETS.items():
            self.assertNotIn(value.encode(), written, name)
            self.assertNotIn(name.encode(), written, name)
            self.assertNotIn(value, self.text(), name)
            self.assertNotIn(name, self.text(), name)
        for name in ("SHLVL", "USER=", "LOGNAME=", "HOME=/", "XDG_"):
            self.assertNotIn(f'Environment="{name}', self.unit().read_text())
        self.assertIn("1 whose name looks like a secret left out", self.text())
        self.assertIn("CONDA_PREFIX, LANG, PATH, RUNTHERE_HOME", self.text())

    def test_a_port_taken_meanwhile_does_not_matter(self):
        with socket.socket() as other:  # another test file, running at the same time
            other.bind(("0.0.0.0", 0))
            other.listen()
            self.assertEqual(self.install(port=other.getsockname()[1]), 0, self.text())

    def test_refusals_write_nothing(self):
        self.host.uid = 0
        self.assert_refused("as root")
        self.host.uid = 4242

        self.environ["RUNTHERE_JOB_ID"] = "0123456789ab"
        self.assert_refused("runthere job")
        del self.environ["RUNTHERE_JOB_ID"]

        self.host.interactive = lambda: False
        self.assert_refused("needs a person")
        self.host.interactive = lambda: True

        self.state(no_manager=True)
        self.assert_refused("systemd user manager")
        self.state(no_manager=False, python_exit=1)
        self.assert_refused("cannot run runthere outside this shell")
        self.state(python_exit=0)

        self.assert_refused("--slots", slots=0)
        self.assert_refused("--docker-gpus", docker_gpus=True)
        self.assert_refused("image name", docker="--privileged")
        self.assert_refused("--port", port=70000)
        self.assert_refused("--bind", bind="-x")
        (self.bin / "docker").unlink()
        self.assert_refused("not installed", docker="python")

        self.probe_ports = True
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            self.assert_refused("cannot listen", bind="127.0.0.1", port=taken.getsockname()[1])

        self.assertEqual(self.asked, [])

    def test_a_python_path_systemd_cannot_run_is_refused(self):
        for path in ('/opt/o"dd/python3', "/opt/o\\dd/python3", "/opt/$dd/python3"):
            self.host.executable = path
            self.assert_refused("cannot reliably start")

    def test_the_address_can_change_while_our_service_listens(self):
        with socket.socket() as ours:  # stands for the running service's socket
            ours.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            ours.bind(("0.0.0.0", 0))
            self.port = ours.getsockname()[1]
            self.install()
            ours.listen()
            self.probe_ports = True
            self.assertEqual(self.install(bind="127.0.0.1"), 0)

    def test_saying_no_installs_nothing(self):
        for answer in ("", "y", "no", "YES"):
            self.answer = answer
            before = self.tree()
            self.forget_calls()
            self.assertEqual(self.install(), 125)
            self.assertEqual(self.tree(), before)
            self.assert_nothing_changed_outside()

    def test_yes_skips_the_question(self):
        self.host.interactive = lambda: False
        self.assertEqual(self.install(yes=True), 0)
        self.assertEqual(self.asked, [])

    def test_a_serve_in_a_terminal_is_not_taken_over(self):
        self.server.mkdir(parents=True)
        holder = subprocess.Popen([sys.executable, "-c", (
            "import fcntl,sys,time\n"
            "f=open(sys.argv[1],'a'); fcntl.flock(f, fcntl.LOCK_EX)\n"
            "print(flush=True); time.sleep(60)"), str(self.server / "serve.lock")],
            stdout=subprocess.PIPE)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        holder.stdout.readline()
        self.assert_refused("Stop it first")

    def test_someone_elses_unit_is_left_alone(self):
        self.unit().parent.mkdir(parents=True)
        self.unit().write_text("[Service]\nExecStart=/bin/true\n")
        self.assert_refused("did not write it")
        with self.assertRaisesRegex(RunthereError, "did not write it"):
            service.remove(self.host)
        self.assertTrue(self.unit().exists())
        self.unit().unlink()
        self.unit().symlink_to("/dev/null")  # a masked unit
        self.assert_refused("did not write it")

    def test_a_worker_that_does_not_stay_up_is_rolled_back(self):
        self.state(crash=["runthere.service"])
        with self.assertRaisesRegex(RunthereError, "did not stay running") as caught:
            self.install(boot=True)
        self.assertIn("cannot listen on", str(caught.exception))  # from the journal
        self.assertNotIn("\x1b", str(caught.exception))
        self.assertFalse(self.config.exists())
        self.assertFalse((self.server / "service.json").exists())
        self.assertEqual(self.state()["enabled"], [])
        self.assertFalse(self.state()["linger"])
        self.assertEqual(calls_to(self.calls(), "loginctl", "enable-linger"), [])

    def test_a_failed_reinstall_puts_the_old_service_back(self):
        self.install()
        before = self.unit().read_bytes(), (self.server / "service.json").read_bytes()
        self.state(linger_denied=True)
        self.forget_calls()
        with self.assertRaisesRegex(RunthereError, "sudo loginctl enable-linger"):
            self.install(boot=True, slots=2)
        self.assertEqual((self.unit().read_bytes(),
                          (self.server / "service.json").read_bytes()), before)
        self.assertEqual(self.state()["enabled"], ["runthere.service"])
        self.assertTrue(self.state()["active"]["runthere.service"])
        self.assertEqual(self.calls()[-1], ["systemctl", "--user", "restart", "runthere.service"])

    def test_an_interrupted_install_is_rolled_back(self):
        def interrupt(seconds):
            raise KeyboardInterrupt

        self.host.sleep = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.install()
        self.assertFalse(self.config.exists())
        self.assertFalse(self.state()["active"]["runthere.service"])

    def test_reinstalling_without_options_keeps_the_recorded_settings(self):
        limits = bounds.Limits(nice=3, max_timeout=600, allow_battery=False)
        self.install(slots=3, docker="img", docker_gpus=True, docker_network="none",
                     stay_awake=True, boot=True, tunnel="me@server", limits=limits)
        record = json.loads((self.server / "service.json").read_text())
        units = self.lines(), self.lines("runthere-tunnel.service")
        self.said.clear()
        self.assertEqual(service.install(service.Options(), self.host), 0, self.text())
        self.assertEqual(json.loads((self.server / "service.json").read_text()), record)
        self.assertEqual((self.lines(), self.lines("runthere-tunnel.service")), units)
        self.assertIn("Slots        3 job(s) at once", self.text())

    def test_an_option_given_on_reinstall_changes_only_that_setting(self):
        self.install(slots=3, docker="img", stay_awake=True,
                     limits=bounds.Limits(nice=3, allow_battery=False))
        self.said.clear()
        self.install(slots=2, limits={"max_timeout": 60})
        record = json.loads((self.server / "service.json").read_text())
        self.assertEqual((record["slots"], record["docker"], record["stay_awake"]),
                         (2, "img", True))
        self.assertEqual((record["limits"]["nice"], record["limits"]["max_timeout"]), (3, 60))
        self.assertIn("slots change from 3 to 2", self.text())

    def test_recorded_settings_can_be_turned_off(self):
        self.install(slots=3, docker="img", docker_gpus=True, docker_network="none",
                     stay_awake=True, boot=True, tunnel="me@server")
        self.said.clear()
        self.install(docker=False, stay_awake=False, boot=False, tunnel=False)
        record = json.loads((self.server / "service.json").read_text())
        self.assertEqual([record[k] for k in ("slots", "docker", "docker_gpus", "docker_network",
                                              "stay_awake", "boot", "tunnel")],
                         [3, None, False, None, False, False, None])
        for said in ("jobs no longer run in img", "no longer kept awake when idle",
                     "lingering, which runthere turned on, is turned off",
                     "Add --bind 0.0.0.0 to listen on the network"):
            self.assertIn(said, self.text())

    def test_reset_goes_back_to_the_defaults(self):
        self.install(slots=3, stay_awake=True, limits=bounds.Limits(nice=3, allow_battery=False))
        self.said.clear()
        self.install(reset=True)
        record = json.loads((self.server / "service.json").read_text())
        self.assertEqual((record["slots"], record["stay_awake"], record["limits"]["nice"]),
                         (1, False, 10))
        self.assertIn("slots change from 3 to 1", self.text())
        self.assertIn("no longer kept awake when idle", self.text())

    def test_reinstalling_says_what_changes(self):
        self.install(docker="img", tunnel="me@server")
        self.said.clear()
        self.install(reset=True)
        text = self.text()
        self.assertIn("Replaces", text)
        self.assertIn("the tunnel to me@server is removed", text)
        self.assertIn("jobs no longer run in img", text)
        self.assertFalse(self.unit("runthere-tunnel.service").exists())
        self.assertEqual(self.state()["enabled"], ["runthere.service"])

    def test_a_limit_that_cannot_be_enforced_is_refused_before_asking(self):
        with mock.patch.object(bounds, "find_systemd_run", return_value=None):
            self.assert_refused("needs systemd", limits=bounds.Limits(memory_mb=500))
        self.assertEqual(self.asked, [])

    def test_boot_turns_lingering_on_and_remove_turns_it_off(self):
        self.install(boot=True)
        self.assertIn(["loginctl", "enable-linger", "4242"], self.calls())
        self.assertTrue(json.loads((self.server / "service.json").read_text())["linger_enabled_by_tool"])
        self.assertIn("starts again at boot", self.text())
        self.assertIn("keeps running", self.text())
        self.assertIn("until your next boot", self.text())
        self.forget_calls()
        self.assertEqual(service.remove(self.host), 0)
        self.assertEqual(calls_to(self.calls(), "loginctl"),
                         [["loginctl", "disable-linger", "4242"]])
        self.assertFalse(self.state()["linger"])

    def test_lingering_someone_else_turned_on_stays(self):
        self.state(linger=True)
        self.install(boot=True)
        self.assertIn("starts again at boot", self.text())
        service.remove(self.host)
        self.assertEqual(calls_to(self.calls(), "loginctl", "enable-linger"), [])
        self.assertEqual(calls_to(self.calls(), "loginctl", "disable-linger"), [])
        self.assertTrue(self.state()["linger"])

    def test_without_boot_the_truth_about_existing_lingering_is_told(self):
        self.state(linger=True)
        self.install()
        self.assertIn("lingering is already on", self.text())
        self.assertIn("starts again at boot", self.text())

    def test_reinstalling_without_boot_undoes_our_lingering(self):
        self.install(boot=True)
        self.said.clear()
        self.install(boot=False)
        self.assertIn("Starts       when you log in", self.text())
        self.assertIn("lingering, which runthere turned on, is turned off", self.text())
        self.assertFalse(self.state()["linger"])
        self.assertFalse(json.loads((self.server / "service.json").read_text())["linger_enabled_by_tool"])

    def test_remove_twice_keeps_tokens_and_data(self):
        self.server.mkdir(parents=True)
        (self.server / "tokens.json").write_text(json.dumps({"a": {"hash": "x", "expires": None}}))
        (self.server / "jobs").mkdir()
        self.install(tunnel="me@server")
        self.forget_calls()
        self.said.clear()
        self.assertEqual(service.remove(self.host), 0)
        self.assertEqual([c for c in self.calls() if c[2] not in ("show-environment", "is-active")], [
            ["systemctl", "--user", "stop", "runthere-tunnel.service"],
            ["systemctl", "--user", "disable", "runthere-tunnel.service"],
            ["systemctl", "--user", "stop", "runthere.service"],
            ["systemctl", "--user", "disable", "runthere.service"],
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "reset-failed", "runthere-tunnel.service"],
            ["systemctl", "--user", "reset-failed", "runthere.service"],
        ])
        self.assertIn("runthere revoke --all", self.text())
        self.assertEqual(list((self.config / "systemd" / "user").iterdir()), [])
        self.assertTrue((self.server / "tokens.json").exists())
        self.assertTrue((self.server / "jobs").is_dir())
        self.assertFalse((self.server / "service.json").exists())

        self.forget_calls()
        self.said.clear()
        self.assertEqual(service.remove(self.host), 0)
        self.assertIn("No background service is installed.", self.text())
        self.assert_nothing_changed_outside()

    def test_remove_without_a_manager_keeps_the_files(self):
        self.install()
        self.state(no_manager=True)
        with self.assertRaisesRegex(RunthereError, "systemd user manager"):
            service.remove(self.host)
        self.assertTrue(self.unit().exists())

    def test_a_job_cannot_remove_the_service(self):
        self.install()
        self.environ["RUNTHERE_JOB_ID"] = "0123456789ab"
        with self.assertRaisesRegex(RunthereError, "runthere job"):
            service.remove(self.host)
        self.assertTrue(self.unit().exists())

    def test_tunnel(self):
        self.install(tunnel="me@server.example")
        forward = f"127.0.0.1:{self.port}:127.0.0.1:{self.port}"
        login = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                 "me@server.example", "true"]
        self.assertEqual(calls_to(self.calls(), "ssh"), [login])
        lines = self.lines("runthere-tunnel.service")
        self.assertIn(
            f'ExecStart="{self.bin / "ssh"}" "-N" "-o" "BatchMode=yes" "-o" '
            '"StrictHostKeyChecking=yes" "-o" "ExitOnForwardFailure=yes" "-o" '
            '"ServerAliveInterval=30" "-o" "ServerAliveCountMax=3" "-R" '
            f'"{forward}" "--" "me@server.example"', lines)
        for setting in ("Restart=always", "RestartSec=15", "StartLimitIntervalSec=0"):
            self.assertIn(setting, lines)
        self.assertNotIn("CONDA", "\n".join(lines))
        self.assertIn(f'"--bind" "127.0.0.1" "--port" "{self.port}"', self.unit().read_text())
        self.assertIn(["systemctl", "--user", "restart", "runthere-tunnel.service"], self.calls())
        self.assertIn("every account on me@server.example", self.text())
        self.assertIn(f"Then on me@server.example: runthere pair --ip 127.0.0.1 --port {self.port}",
                      self.text())

    def test_tunnel_targets(self):
        for bad in ("", "-oProxyCommand=x", "me@server -p 22", "me@ser\nver", "a\tb", "a\x07b"):
            self.assert_refused("--tunnel takes", tunnel=bad)
            self.assertEqual(calls_to(self.calls(), "ssh"), [])
        self.assert_refused("127.0.0.1", tunnel="me@server", bind="192.0.2.5")

    def test_tunnel_needs_a_key_login(self):
        self.state(ssh="fail")
        self.assert_refused("cannot log in", tunnel="me@server")
        self.assertEqual(len(calls_to(self.calls(), "ssh")), 1)

    def test_a_login_that_needs_the_agent_is_pointed_out(self):
        self.state(ssh="agent-only")
        self.environ["SSH_AUTH_SOCK"] = "/nowhere"
        self.install(tunnel="me@server")
        self.assertIn("works only with your ssh agent", self.text())

    def test_a_tunnel_that_does_not_stay_up_undoes_everything(self):
        self.state(crash=["runthere-tunnel.service"])
        with self.assertRaisesRegex(RunthereError, "already taken"):
            self.install(tunnel="me@server")
        self.assertFalse(self.config.exists())
        self.assertEqual(self.state()["enabled"], [])
        self.assertFalse(self.state()["active"]["runthere.service"])

    def test_status_reports_installed_job_settings(self):
        limits = bounds.Limits(nice=3, max_timeout=600, allow_battery=False)
        self.install(slots=3, docker="img", docker_gpus=True, docker_network="none",
                     limits=limits)
        with mock.patch.object(service, "Host", return_value=self.host), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["service", "status", "--json"]), 0)
        status = json.loads(out.getvalue())["data"]
        self.assertEqual((status["slots"], status["docker"], status["docker_network"],
                          status["docker_gpus"], status["limits"]),
                         (3, "img", "none", True, limits.public()))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(service.show_status(self.host), 0)
        for value in ("3 job(s) at once", "Docker image img", "network: none",
                      "GPUs: yes", limits.summary()):
            self.assertIn(value, out.getvalue())

        (self.server / "service.json").write_text("{}")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(service.show_status(self.host), 0)
        self.assertNotIn("Jobs run", out.getvalue())
        self.assertNotIn("Limits", out.getvalue())

    def test_status(self):
        status = service.gather_status(self.host)
        self.assertEqual((status["installed"], status["running"]), (False, False))
        self.install(tunnel="me@server", boot=True)
        status = service.gather_status(self.host)
        self.assertEqual(status["problems"], [])
        self.assertEqual((status["installed"], status["running"], status["starts"],
                          status["survives_logout"]), (True, True, "boot", True))
        self.assertEqual(status["tunnel"], {"target": "me@server", "active": True})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(service.show_status(self.host), 0)
        self.assertIn("runthere service: running", out.getvalue())
        self.assertIn("on the host", out.getvalue())
        self.assertNotIn("GPUs:", out.getvalue())
        self.assertEqual(json.loads(json.dumps(service.gather_status(self.host)))["port"],
                         self.port)

        (self.bin / "python3").rename(self.bin / "moved")
        self.kill_holder()
        self.state(active={})
        problems = " ".join(service.gather_status(self.host)["problems"])
        for part in ("not running; start it with: systemctl --user restart runthere.service",
                     "tunnel is not running", "is gone"):
            self.assertIn(part, problems)

    def test_the_record_follows_the_installed_runthere_home(self):
        self.install(boot=True)
        other = self.root / "other"
        self.environ["RUNTHERE_HOME"] = str(other)
        self.assertEqual(service.gather_status(self.host)["port"], self.port)
        service.remove(self.host)
        self.assertFalse(self.state()["linger"])
        self.assertFalse(other.exists())

    def isolated_units(self, value: str, target: str):
        """Units with awkward text in a folder that only a test-mode systemd will read."""
        odd = self.root / "odd dir 100%"
        odd.mkdir()
        (odd / "python3").symlink_to(sys.executable)
        home = self.rt / 'odd % $home "q"'
        plan = service.Plan(home, "127.0.0.1", 7722, 1, None, False, False, False, target,
                            "/bin/true", str(odd / "python3"), {"PATH": value}, 0)
        plan.server.mkdir(parents=True)
        units, empty, run = self.root / "units", self.root / "empty", self.root / "run"
        for directory in (units / "default.target.wants", empty, run):
            directory.mkdir(parents=True)
        run.chmod(0o700)
        (units / "default.target").write_text("[Unit]\nDescription=test\n")
        systemd = service.Systemd(self.host)
        for name in service.NAMES:
            (units / service.UNITS[name]).write_bytes(systemd.render(name, plan))
            (units / "default.target.wants" / service.UNITS[name]).symlink_to(
                units / service.UNITS[name])
        environment = {
            "PATH": "/usr/bin:/bin", "HOME": str(self.home), "XDG_RUNTIME_DIR": str(run),
            "SYSTEMD_UNIT_PATH": str(units), "SYSTEMD_GENERATOR_PATH": str(empty),
            "SYSTEMD_ENVIRONMENT_GENERATOR_PATH": str(empty),
        }
        return plan, units, environment

    @unittest.skipUnless(shutil.which("systemd-analyze"), "needs systemd-analyze")
    def test_systemd_accepts_the_units(self):
        _, units, environment = self.isolated_units("/bin", "me@server")
        environment["SYSTEMD_UNIT_PATH"] += ":"  # and the system's own targets
        done = subprocess.run(
            [shutil.which("systemd-analyze"), "--user", "verify",
             *(str(units / service.UNITS[n]) for n in service.NAMES)],
            env=environment, capture_output=True, text=True, timeout=60,
        )
        ours = [l for l in done.stderr.splitlines() if "runthere" in l or str(self.root) in l]
        if done.returncode and not ours:
            self.skipTest(f"systemd-analyze cannot run here: {done.stderr[:200]}")
        self.assertEqual((done.returncode, ours), (0, []), done.stderr)

    @unittest.skipUnless(os.path.exists("/usr/lib/systemd/systemd"), "needs systemd")
    def test_systemd_reads_back_what_was_meant(self):
        value = '/a b:/100%:$x:${y}:"q":\\:%h'
        plan, _, environment = self.isolated_units(value, "me%h$USER@server")
        # `--test` loads the units, prints them and exits. It starts nothing.
        done = subprocess.run(["/usr/lib/systemd/systemd", "--user", "--test"],
                              env=environment, capture_output=True, text=True, timeout=60)
        if done.returncode or "Unit runthere.service:" not in done.stdout:
            self.skipTest("this systemd cannot load units in test mode here")
        lines = [line.strip() for line in done.stdout.splitlines()]
        for expected in (f"Environment: PATH={value}", f"WorkingDirectory: {plan.server}"):
            self.assertIn(expected, lines)
        # `$$` stays as written until the start, when it becomes one `$`.
        self.assertTrue(any(l.startswith("Command Line:") and "me%h" in l and "USER@server" in l
                            for l in lines))


class MacTests(ServiceCase):
    platform = "darwin"

    def test_a_limit_that_cannot_be_enforced_is_refused_before_asking(self):
        for wanted in (bounds.Limits(memory_mb=500), bounds.Limits(cpus=1.5)):
            self.assert_refused("no way to hold", limits=wanted)
        self.assertEqual(self.asked, [])

    def plist(self, label="runthere.worker") -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{label}.plist"

    def test_a_homebrew_python_is_recorded_through_opt(self):
        python = self.homebrew()
        self.assertEqual(self.install(), 0, self.text())
        data = plistlib.loads(self.plist().read_bytes())
        self.assertEqual(data["ProgramArguments"][0], str(python))

    def test_install(self):
        self.environ["PATH"] = f'{self.bin}{os.pathsep}/a b/<&>"%$'
        self.assertEqual(self.install(), 0)
        data = plistlib.loads(self.plist().read_bytes())
        log = str(self.server / "service.log")
        self.assertEqual(data["ProgramArguments"], [
            str(self.bin / "python3"), "-m", "runthere", "serve", "--no-code",
            "--bind", "0.0.0.0", "--port", str(self.port)])
        self.assertEqual(data["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual((data["RunAtLoad"], data["ThrottleInterval"], data["ProcessType"]),
                         (True, 10, "Interactive"))
        self.assertEqual((data["StandardOutPath"], data["StandardErrorPath"]), (log, log))
        self.assertEqual(data["EnvironmentVariables"]["PATH"], self.environ["PATH"])
        self.assertEqual(data["EnvironmentVariables"]["RUNTHERE_HOME"], str(self.rt))
        self.assertEqual(stat.S_IMODE((self.server / "service.log").stat().st_mode), 0o600)
        written = self.plist().read_bytes()
        for value in SECRETS.values():
            self.assertNotIn(value.encode(), written)

        label = "gui/4242/runthere.worker"
        steps = [c for c in self.calls() if c[0] == "launchctl" and c[1] != "print"]
        self.assertEqual(steps, [
            ["launchctl", "enable", label],
            ["launchctl", "bootstrap", "gui/4242", str(self.plist())],
        ])
        self.assertEqual(calls_to(self.calls(), "loginctl"), [])
        self.assertIn("when you log in", self.text())
        self.assertIn("no earlier start", self.text())
        self.assertIn(f"               {log}", self.said)  # listed before asking
        self.assertIn(f"launchctl bootout {label}", self.text())
        self.assertIn(f"tail -f {log}", self.text())

    def test_boot_is_not_pretended(self):
        self.install(boot=True)
        self.assertIn("--boot changes nothing here", self.text())
        self.assertIn("starts again when you next log in", self.text())
        self.assertEqual(calls_to(self.calls(), "loginctl"), [])
        self.assertEqual(service.gather_status(self.host)["starts"], "login")

    def test_reinstall_tunnel_and_remove_twice(self):
        self.install(tunnel="me@server")
        data = plistlib.loads(self.plist("runthere.tunnel").read_bytes())
        self.assertEqual(data["ProgramArguments"][0], str(self.bin / "ssh"))
        self.assertEqual(data["ProgramArguments"][-2:], ["--", "me@server"])
        self.assertEqual((data["KeepAlive"], data["ThrottleInterval"]), (True, 15))
        self.assertEqual(set(data["EnvironmentVariables"]), {"PATH", "RUNTHERE_HOME"})

        self.forget_calls()
        self.install(tunnel="me@server")
        self.assertIn(["launchctl", "bootout", "gui/4242/runthere.worker"], self.calls())
        self.assertEqual(service.gather_status(self.host)["problems"], [])

        self.forget_calls()
        self.assertEqual(service.remove(self.host), 0)
        self.assertEqual([c for c in self.calls() if c[1] == "bootout"], [
            ["launchctl", "bootout", "gui/4242/runthere.tunnel"],
            ["launchctl", "bootout", "gui/4242/runthere.worker"],
        ])
        self.assertFalse(self.plist().exists() or self.plist("runthere.tunnel").exists())
        self.forget_calls()
        self.assertEqual(service.remove(self.host), 0)
        self.assert_nothing_changed_outside()

    def test_failure_is_rolled_back(self):
        self.state(crash=["runthere.worker"])
        with self.assertRaisesRegex(RunthereError, "did not stay running"):
            self.install()
        self.assertFalse(self.plist().exists())
        self.assertEqual(self.state()["active"], {})

    def test_a_port_taken_meanwhile_does_not_matter(self):
        with socket.socket() as other:  # another test file, running at the same time
            other.bind(("0.0.0.0", 0))
            other.listen()
            self.assertEqual(self.install(port=other.getsockname()[1]), 0, self.text())

    def test_refusals_write_nothing(self):
        self.state(no_manager=True)
        self.assert_refused("Log in on the Mac")
        self.state(no_manager=False)
        self.host.uid = 0
        self.assert_refused("as root")
        self.host.uid = 4242
        self.environ["RUNTHERE_JOB_ID"] = "x"
        self.assert_refused("runthere job")


class OtherTests(unittest.TestCase):
    def test_other_systems(self):
        host = service.Host(platform="win32", environ={"PATH": ""}, uid=4242)
        with self.assertRaisesRegex(RunthereError, "Linux and macOS"):
            service.remove(host)

    def test_command_line(self):
        parser = argparse.ArgumentParser()
        service.add_arguments(parser)
        with mock.patch.object(service, "install", return_value=0) as install:
            args = parser.parse_args(["install", "--boot", "--tunnel", "u@h", "--stay-awake",
                                      "--bind", "127.0.0.1", "--port", "9", "--slots", "2",
                                      "--docker", "i", "--docker-gpus", "--yes"])
            args.handler(args)
        install.assert_called_once_with(service.Options(
            True, "u@h", True, "127.0.0.1", 9, 2, "i", True, True))
        self.assertTrue(parser.parse_args(["status", "--json"]).json)
        self.assertTrue(parser.parse_args(["remove"]).handler)

    def test_the_runner_reports_instead_of_raising(self):
        done = service.run_program(["no-such-program"], env={"PATH": "/nonexistent"})
        self.assertEqual(done.code, 127)


if __name__ == "__main__":
    unittest.main()
