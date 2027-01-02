"""What a person or an agent is told on the way to a first job, and when a step fails."""

import contextlib
import fcntl
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, owner, security, system
from runthere.cli import main, save_host
from runthere.client import Worker, pair
from runthere.store import server_dir
from workercase import WorkerCase
from helpers import environment

FIRST_JOB = "mkdir -p ~/runthere-test && cd ~/runthere-test && runthere run -- uname -n"


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class AddressTests(unittest.TestCase):
    IP = ("1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
          "2: nat0    inet 10.0.2.15/24 brd 10.0.2.255 scope global dynamic nat0\\  x\n"
          "3: priv0    inet 10.77.0.2/24 brd 10.77.0.255 scope global priv0\\  x\n"
          "4: docker0    inet 172.17.0.1/16 scope global docker0\\  x\n"
          "5: br-a4ad18    inet 172.21.0.1/16 scope global br-a4ad18\\  x\n")
    IFCONFIG = ("lo0: flags=8049<UP,LOOPBACK> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n"
                "en0: flags=8863<UP> mtu 1500\n\tinet6 fe80::1%en0 prefixlen 64\n"
                "\tinet 192.168.1.5 netmask 0xffffff00 broadcast 192.168.1.255\n"
                "bridge100: flags=8a63<UP> mtu 1500\n\tinet 192.168.64.1 netmask 0xffffff00\n"
                "bridge0: flags=8863<UP> mtu 1500\n\tinet 169.254.7.2 netmask 0xffff0000\n"
                "\tinet 192.168.77.1 netmask 0xffffff00\n")

    def test_the_addresses_of_every_network_interface(self):
        self.assertEqual(system.parse_interfaces(self.IP), ["10.0.2.15", "10.77.0.2"])
        self.assertEqual(system.parse_interfaces(self.IFCONFIG),
                         ["192.168.1.5", "169.254.7.2", "192.168.77.1"])

    def test_podman_lxd_and_incus_bridges_are_excluded(self):
        sample = (
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "2: eth0  inet 192.168.1.25/24 brd 192.168.1.255 scope global eth0\n"
            "3: podman0 inet 10.88.0.1/16 brd 10.88.255.255 scope global podman0\n"
            "4: lxdbr0  inet 10.10.10.1/24 brd 10.10.10.255 scope global lxdbr0\n"
            "5: lxcbr0  inet 10.0.3.1/24 brd 10.0.3.255 scope global lxcbr0\n"
            "6: incusbr0 inet 10.20.30.1/24 brd 10.20.30.255 scope global incusbr0\n"
        )
        self.assertEqual(system.parse_interfaces(sample), ["192.168.1.25"])

    def test_without_a_default_route_the_interfaces_still_say(self):
        def no_route(*args):
            raise OSError(101, "Network is unreachable")

        with mock.patch.object(socket.socket, "connect", no_route), \
                mock.patch.object(system.portable, "find_program", return_value=None), \
                mock.patch.object(system, "_output", return_value=self.IP):
            self.assertEqual(system.local_addresses(), ["10.0.2.15", "10.77.0.2"])
            # What `find` searches unasked is no wider for it.
            self.assertEqual(system.local_addresses(every_interface=False), ["127.0.0.1"])


class Command(unittest.TestCase):
    """The command line in this process, on a machine where nothing is set up."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNTHERE_")}
        env.update({"HOME": str(self.root / "user"), "RUNTHERE_HOME": str(self.root / "home")})
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        (self.root / "user").mkdir()

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exc:  # --help
                code = exc.code
        return code, out.getvalue(), err.getvalue()


class StartingOutTests(Command):
    def test_python_files_in_the_current_folder_are_not_taken_for_pythons_own(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("json.py", "secrets.py", "queue.py"):
                (Path(folder) / name).write_text("raise SystemExit('the project ran')\n")
            result = subprocess.run([sys.executable, "-m", "runthere", "--version"], cwd=folder,
                                    env=environment(Path(folder) / "home"), capture_output=True,
                                    text=True, timeout=60)
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_bare_command_says_where_to_start(self):
        code, _, err = self.run_command()
        self.assertEqual(code, 2)
        for text in ("Start here:", "runthere serve", "runthere pair --ip <address>",
                     "runthere run -- <command>", "new-token"):
            self.assertIn(text, err)

    def test_help_says_where_to_start(self):
        code, out, _ = self.run_command("--help")
        self.assertEqual(code, 0)
        self.assertIn("Start here:\n  runthere serve ", out)

    def test_unpaired_commands_say_how_to_pair(self):
        for argv in (("check",), ("jobs",), ("run", "--", "true")):
            code, _, err = self.run_command(*argv)
            self.assertEqual(code, 125, argv)
            self.assertIn("not paired", err)
            self.assertIn("`runthere serve`", err)
            self.assertIn("a coding agent should ask its user", err)

    def test_unpaired_run_from_home_says_to_pair_first(self):
        previous = os.getcwd()
        os.chdir(self.root / "user")
        self.addCleanup(os.chdir, previous)
        code, _, err = self.run_command("run", "--", "uname", "-n")
        self.assertEqual(code, 125)
        self.assertIn("not paired", err)

    def test_unpaired_json_is_an_auth_error_that_ends(self):
        for argv in (("check", "--json"), ("run", "--json", "--", "true"), ("jobs", "--json")):
            code, out, _ = self.run_command(*argv)
            reply = json.loads(out)
            self.assertEqual((code, reply["error"]["type"], reply["next"]), (125, "auth", None))

    def test_run_from_home_offers_a_first_job(self):
        save_host("box", security.encode_token("127.0.0.1", unused_port(), "0" * 64, "s"))
        code, _, err = self.run_command("run", "--dir", str(self.root / "user"), "--", "true")
        self.assertEqual(code, 125)
        self.assertIn(FIRST_JOB, err)

    def test_pair_without_input_sends_the_person_to_a_terminal(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            code, _, err = self.run_command("pair")
        self.assertEqual(code, 125)
        self.assertIn("in your own terminal", err)
        self.assertNotIn("as options", err)

    def test_forget_says_how_to_withdraw_the_access(self):
        save_host("box", security.encode_token("127.0.0.1", 1, "0" * 64, "s"))
        code, _, err = self.run_command("forget", "box")
        self.assertEqual(code, 0)
        self.assertIn("runthere tokens", err)
        self.assertIn("runthere revoke <ID>", err)

    def test_a_second_serve_points_to_code(self):
        lock = open(server_dir() / "serve.lock", "a")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, _, err = self.run_command("serve", "--bind", "127.0.0.1", "--no-keep-awake")
        self.assertEqual(code, 125)
        self.assertIn("runthere code", err)

    def test_a_taken_port_suggests_another(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            code, _, err = self.run_command("serve", "--bind", "127.0.0.1", "--port", str(port),
                                            "--no-keep-awake")
        self.assertEqual(code, 125)
        self.assertIn(f"runthere serve --port {port + 1}", err)

    def test_an_unreachable_worker_mentions_its_firewall(self):
        port = unused_port()
        worker = Worker(security.encode_token("127.0.0.1", port, "0" * 64, "s"))
        with self.assertRaisesRegex(RunthereError, f"firewall allows TCP port {port}"):
            worker.status()

    def test_errors_say_where_to_look_next(self):
        for argv, hint in ((("use", "nope"), "see `runthere hosts`"),
                           (("forget", "nope"), "see `runthere hosts`"),
                           (("revoke", "nope"), "see `runthere tokens`"),
                           (("login", "nope"), "`runthere new-token` on the worker makes one"),
                           (("wait", "nope"), "see `runthere jobs`"),
                           (("run", "--"), "runthere run -- python3 train.py")):
            code, _, err = self.run_command(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn(hint, err, argv)

    def test_an_unreachable_worker_is_named_without_an_error_number(self):
        with self.assertRaises(RunthereError) as refused:
            pair("127.0.0.1", 1, "AAAA-AAAA", "guess")
        self.assertIn("cannot reach 127.0.0.1:1", str(refused.exception))
        self.assertNotRegex(str(refused.exception), r"Errno|WinError")


class ServeTextTests(unittest.TestCase):
    def hints(self, bind, addresses, port=7722):
        from runthere.cli import serve_hints

        return "\n".join(serve_hints(bind, addresses, port))

    def test_on_a_network(self):
        text = self.hints("0.0.0.0", ["192.168.1.42"])
        self.assertIn("(install runthere there first):  runthere pair --ip 192.168.1.42", text)
        self.assertIn("allow TCP port 7722", text)
        self.assertNotIn("another", text)
        self.assertNotIn("--port", text)

    def test_several_addresses_and_another_port(self):
        text = self.hints("0.0.0.0", ["192.168.1.42", "100.64.0.1"], 7799)
        self.assertIn("runthere pair --ip 192.168.1.42,100.64.0.1 --port 7799", text)
        self.assertIn("100.64.0.1 is Tailscale", text)

    def test_several_network_addresses_without_tailscale(self):
        text = self.hints("0.0.0.0", ["192.168.1.42", "10.0.0.7"], 7799)
        self.assertIn("runthere pair --ip 192.168.1.42 --port 7799", text)
        self.assertIn("another one listed above", text)

    def test_loopback_lists_the_tunnel_before_pairing(self):
        text = self.hints("127.0.0.1", ["127.0.0.1"], 7799)
        tunnel = text.index("runthere tunnel user@that-machine --port 7799")
        self.assertLess(tunnel, text.index("runthere pair --ip 127.0.0.1 --port 7799"))

    def test_localhost_has_the_same_hints_as_numeric_loopback(self):
        self.assertEqual(
            self.hints("localhost", ["localhost"], 7799),
            self.hints("127.0.0.1", ["127.0.0.1"], 7799),
        )

    def test_wsl_names_the_address_that_works_from_windows(self):
        from runthere.cli import serve_hints

        text = "\n".join(serve_hints("0.0.0.0", ["172.22.0.2"], 7799, wsl=True))
        self.assertIn("use --ip 127.0.0.1 --port 7799", text)
        self.assertNotIn("WSL", self.hints("0.0.0.0", ["172.22.0.2"]))

    def test_without_a_network_no_address_is_offered(self):
        text = self.hints("0.0.0.0", ["127.0.0.1"])
        self.assertIn("No network address was found", text)
        self.assertNotIn("pair --ip", text)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class CodeHintTests(unittest.TestCase):
    """`code` says how to pair with the worker that is serving."""

    def code(self, bind, port: int = 7722) -> str:
        """What `code` prints while a worker serves on `bind`, or with none serving."""
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"RUNTHERE_HOME": home}), \
                mock.patch.object(system, "local_addresses",
                                  return_value=["192.168.1.42", "100.64.0.1"]):
            control = owner.Control(server_dir())
            said = io.StringIO()
            with open(server_dir() / "serve.lock", "a") as instance:
                if bind:
                    self.assertTrue(owner.acquire_serve_lock(instance))
                    control.mark_running(bind, port)
                with contextlib.redirect_stderr(said):
                    self.assertEqual(main(["code"]), 0)
            return said.getvalue()

    def test_it_ends_with_the_command_to_pair(self):
        text = self.code("0.0.0.0")
        self.assertIn("address      192.168.1.42, 100.64.0.1   port 7722", text)
        self.assertIn("runthere pair --ip 192.168.1.42,100.64.0.1\n", text)
        self.assertIn("100.64.0.1 is Tailscale", text)
        # what `setup` reads out of it
        self.assertRegex(text, r"Pairing code:\s+\S+")
        self.assertRegex(text, r"Whoever pairs with it gets access that (.+)\.")

    def test_one_address_and_another_port(self):
        text = self.code("10.1.2.3", 7799)
        self.assertIn("runthere pair --ip 10.1.2.3 --port 7799", text)
        self.assertNotIn("192.168.1.42", text)

    def test_a_worker_on_loopback_gets_the_tunnel(self):
        text = self.code("127.0.0.1", 7799)
        self.assertIn("runthere tunnel user@that-machine --port 7799", text)
        self.assertIn("runthere pair --ip 127.0.0.1 --port 7799", text)

    def test_no_address_is_offered_with_nothing_serving(self):
        text = self.code(None)
        self.assertIn("is not running here", text)
        self.assertNotIn("pair --ip", text)


class WorkerMessageTests(WorkerCase):
    def test_pairing_prints_a_first_job_to_try(self):
        code = self.server.auth.create_code()
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            status = main(["pair", "--ip", "127.0.0.1", "--port",
                           str(self.server.server_address[1]), "--code", code])
        self.assertEqual(status, 0, err.getvalue())
        self.assertIn(FIRST_JOB, err.getvalue())
        self.assertIn("runthere agent install", err.getvalue())

    def test_a_wrong_code_says_what_to_do(self):
        self.server.auth.create_code()
        port = self.server.server_address[1]
        for _ in range(4):
            with self.assertRaisesRegex(RunthereError, "run `runthere pair` again"):
                pair("127.0.0.1", port, "AAAA-AAAA", "guess")
        with self.assertRaisesRegex(RunthereError, "Run `runthere code` on the worker"):
            pair("127.0.0.1", port, "AAAA-AAAA", "guess")

    def test_a_command_the_worker_lacks_is_named(self):
        worker = self.worker()
        (self.root / "empty").mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "empty")}):
            job = worker.submit(self.project, ["python", "train.py"]).job
            self.assertEqual(self.wait(worker, job["id"])["exit_code"], 127)
        log = worker.read_log(job["id"], 0)[0].decode()
        self.assertIn("'python' was not found on the worker (try python3)", log)

    def test_an_unknown_job_is_named(self):
        with self.assertRaisesRegex(RunthereError, "job 000000000000 not found on this worker"):
            self.worker().job("000000000000")


if __name__ == "__main__":
    unittest.main()
