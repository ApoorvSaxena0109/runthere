"""`runthere setup user@host`, against a fake ssh that runs the "other machine" here,
in a HOME of its own. No sshd, no service manager, loopback only."""

import argparse
import contextlib
import io
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import cli, remote
from helpers import free_port

SOURCES = Path(__file__).resolve().parents[1] / "src"

FAKE_SSH = """#!%(python)s
import os, sys
args = sys.argv[1:]
with open(%(log)r, "a") as log:
    log.write(" ".join(args) + "\\n")
if "-G" in args:
    print("hostname 127.0.0.1"); sys.exit()
if "-O" in args:
    sys.exit()
rest = args[args.index("--") + 2:]
env = dict(os.environ, HOME=%(there)r, SSH_CONNECTION="127.0.0.1 1 127.0.0.1 22",
           SHELL="/bin/bash", PATH=%(bin)r + ":/usr/bin:/bin")
env.pop("RUNTHERE_HOME", None)
os.execve("/bin/sh", ["sh", "-c", " ".join(rest)], env)
"""

FAKE_UV = """#!/bin/sh
echo "$*" >> "$HOME/uv.log"
mkdir -p "$HOME/.local/bin"
cp %(shim)s "$HOME/.local/bin/runthere"
"""

# The installed program, except that its "service" is a plain `serve` whose PID is kept.
SHIM = """#!/bin/sh
export PYTHONPATH=%(sources)s
if [ "$1 $2" = "service install" ]; then
  echo "$*" >> "$HOME/service.log"
  [ -f "$HOME/refuse" ] && exit 125
  shift 2
  trap '' HUP  # or the terminal that ssh -t made can close before nohup has acted
  run="-m runthere"
  [ -f "$HOME/slow" ] && run=%(slow)s
  nohup %(python)s $run serve --no-code --no-keep-awake --bind 127.0.0.1 "$@" \\
    > "$HOME/serve.out" 2>&1 &
  echo $! > "$HOME/serve.pid"
  exit 0
fi
exec %(python)s -m runthere "$@"
"""

# A `serve` that takes a while to record its port, as a busy machine does.
SLOW_SERVE = """import sys, time
from runthere import cli, owner
mark = owner.Control.mark_running

def late(*args):
    time.sleep(3)
    mark(*args)

owner.Control.mark_running = late
sys.exit(cli.main(sys.argv[1:]))
"""


def program(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


@unittest.skipIf(os.name == "nt", "the fake machine needs a POSIX shell")
class SetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.there, self.here = root / "there", root / "here"
        self.there.mkdir()
        self.log = root / "ssh.log"
        words = {"python": sys.executable, "log": str(self.log), "there": str(self.there),
                 "bin": str(root / "remotebin"), "sources": shlex.quote(str(SOURCES)),
                 "shim": shlex.quote(str(root / "shim")),
                 "slow": shlex.quote(str(program(root / "slow.py", SLOW_SERVE)))}
        program(root / "shim", SHIM % words)
        program(root / "bin" / "ssh", FAKE_SSH % words)
        program(root / "remotebin" / "uv", FAKE_UV % words)
        patch = mock.patch.dict(os.environ, {
            "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            "RUNTHERE_HOME": str(self.here), "HOME": str(root / "me")})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("RUNTHERE_JOB_ID", None)
        self.port = free_port()
        self.addCleanup(self.stop_worker)

    def stop_worker(self):
        with contextlib.suppress(OSError, ValueError):
            pid = int((self.there / "serve.pid").read_text())
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                os.kill(pid, 0)  # raises once it is gone
                with contextlib.suppress(ChildProcessError):
                    os.waitpid(pid, os.WNOHANG)
                time.sleep(0.05)

    def setup_(self, *more, answer="yes", terminal=True):
        out, err = io.StringIO(), io.StringIO()
        asked = mock.patch.multiple(remote, _interactive=lambda: terminal,
                                    _ask=lambda prompt: answer)
        with asked, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["setup", "me@box", "--port", str(self.port), *more])
        return code, out.getvalue(), err.getvalue()

    def read(self, name):
        path = self.there / name
        return path.read_text() if path.exists() else ""

    def test_waits_until_the_new_worker_has_recorded_its_port(self):
        (self.there / "slow").touch()
        code, _, err = self.setup_()
        self.assertEqual(code, 0, err + self.read("serve.out"))

    def test_setup_uses_environment_from_the_remote_login_profile(self):
        profile_bin = self.there / "profile-bin"
        profile_bin.mkdir()
        remote_uv = self.there.parent / "remotebin" / "uv"
        profile_uv = program(profile_bin / "uv", FAKE_UV % {
            "shim": shlex.quote(str(self.there.parent / "shim"))})
        remote_uv.unlink()
        profile_home = self.there / "profile-home"
        (self.there / ".bash_profile").write_text(
            f'export RUNTHERE_HOME={shlex.quote(str(profile_home))}\n'
            f'export PATH={shlex.quote(str(profile_bin))}:"$PATH"\n'
        )

        code, _, err = self.setup_()

        self.assertEqual(code, 0, err + self.read("serve.out"))
        self.assertTrue(profile_uv.exists())
        self.assertTrue((profile_home / "server").is_dir())
        self.assertIn("tool install", self.read("uv.log"))
        self.assertIn("service install --port", self.read("service.log"))

    def test_installs_starts_and_pairs_after_a_yes(self):
        code, out, err = self.setup_()
        self.assertEqual(code, 0, err + self.read("serve.out"))
        self.assertIn("tool install", self.read("uv.log"))
        self.assertIn("service install --port", self.read("service.log"))
        hosts = cli.load_hosts()
        self.assertEqual(len(hosts["hosts"]), 1)
        token = next(iter(hosts["hosts"].values()))["token"]
        self.assertNotIn(token, out + err)  # nothing secret lands in a transcript
        self.assertNotIn("Pairing code:", err)
        self.assertIn("Access ends", err)
        out_, err_ = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_), contextlib.redirect_stderr(err_):
            self.assertEqual(cli.main(["check", "--json"]), 0, err_.getvalue())

        # A second time: nothing to install or start, only a new pairing.
        before = self.read("uv.log"), self.read("service.log")
        code, _, err = self.setup_()
        self.assertEqual(code, 0, err)
        self.assertIn("already serving", err)
        self.assertEqual((self.read("uv.log"), self.read("service.log")), before)

    def test_the_summary_says_which_side_to_upgrade(self):
        args = argparse.Namespace(target="me@box", boot=False, docker=None, port=None,
                                  no_service=False, source=None)
        for version, said in (("0.0.9", "me@box is older: upgrade runthere there, then restart"),
                              ("999.0", "This computer is older: upgrade runthere here")):
            there = {"has": set(), "os": "Linux", "runthere": "/r",
                     "version": f"runthere {version}"}
            self.assertIn(said, "\n".join(remote._summary(there, args)))
        there["version"] = f"runthere {remote.__version__}"
        self.assertNotIn("older", "\n".join(remote._summary(there, args)))

    def test_a_worker_bound_to_localhost_is_not_paired_over_the_network(self):
        args = argparse.Namespace(target="me@box", ip="192.0.2.1", name=None, boot=False)
        ssh = mock.Mock()
        ssh.script.return_value = "Pairing code: 1234-5678\n"
        with self.assertRaisesRegex(remote.RunthereError, "listens to that machine only"):
            remote._pair(args, ssh, {"runthere": "/r"}, {"bind": "localhost", "port": self.port})

    def test_options_a_serve_in_a_terminal_cannot_take_are_refused(self):
        code, _, err = self.setup_()
        self.assertEqual(code, 0, err + self.read("serve.out"))
        before = self.read("service.log"), cli.load_hosts()
        code, _, err = self.setup_("--docker", "python:3")
        self.assertEqual(code, 125, err)
        self.assertIn("cannot apply --docker", err)
        self.assertNotIn("Type yes", err)
        self.assertEqual((self.read("service.log"), cli.load_hosts()), before)

    def test_a_running_service_is_set_up_again_for_an_option_it_lacks(self):
        status = '{"data": {"serving": true, "server": {"port": 7722}, "service": "/u"}}'
        args = argparse.Namespace(target="me@box", boot=True, docker=None, port=None,
                                  no_service=False, source=None)
        there = {"has": set(), "os": "Linux", "runthere": "/r", "status": status}
        self.assertEqual(remote._not_applied(there, args), ["--boot"])
        said = "\n".join(remote._summary(there, args))
        self.assertIn("set up its background service again, for --boot", said)
        self.assertNotIn("Without --boot", said)
        there["linger"] = "yes"
        self.assertEqual(remote._not_applied(there, args), [])
        self.assertIn("use the worker already serving", "\n".join(remote._summary(there, args)))

    def test_without_a_yes_nothing_changes_there(self):
        code, _, err = self.setup_(answer="y")
        self.assertEqual(code, 125, err)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(list(self.there.iterdir()), [])
        self.assertEqual(cli.load_hosts()["hosts"], {})

    def test_a_refused_service_leaves_nothing_serving(self):
        (self.there / "refuse").touch()
        code, _, err = self.setup_()
        self.assertEqual(code, 125, err)
        self.assertIn("not installed", err)
        self.assertFalse((self.there / "serve.pid").exists())
        self.assertEqual(cli.load_hosts()["hosts"], {})

    def test_no_service(self):
        code, _, err = self.setup_("--no-service")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read("service.log"), "")
        self.assertIn("runthere pair", err)

    def test_needs_a_person_outside_a_job(self):
        code, _, err = self.setup_(terminal=False)
        self.assertEqual(code, 125, err)
        self.assertIn("needs a person", err)
        with mock.patch.dict(os.environ, {"RUNTHERE_JOB_ID": "a" * 12}):
            code, _, err = self.setup_()
        self.assertIn("runthere job", err)
        self.assertFalse(self.log.exists())

    def test_a_target_is_never_an_option(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(remote, "_interactive", lambda: True), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = cli.main(["setup", "--", "-oProxyCommand=x"])
        self.assertNotEqual(code, 0)
        self.assertFalse(self.log.exists())

    @mock.patch.object(remote.portable, "WINDOWS", True)
    @mock.patch.object(remote.portable, "find_program", return_value="ssh")
    @mock.patch.object(remote.subprocess, "run")
    def test_script_uses_posix_shell_inside_fish_and_detaches_stdin(self, run, _find_program):
        run.return_value = subprocess.CompletedProcess([], 0, stdout=b"")
        remote.Ssh("me@box").script("echo ready")

        command = run.call_args.args[0][-1]
        self.assertIn("fish) exec", command)
        self.assertIn('sh -c "$argv[1]"', command)
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
