"""The client where its surroundings are odd: no home directory, closed standard streams
and a damaged entry among the saved workers."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from helpers import environment
from test_first_run import Command

from runthere import RunthereError, check, cli, download, manifest, security
from runthere.store import home, user_home, write_json

ERROR = 125


def no_home():
    """Path.home() as in a container run with a user ID that has no passwd entry."""
    return mock.patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory."))


class NoHomeDirectoryTests(Command):
    def test_without_a_home_or_runthere_home_the_message_says_what_to_set(self):
        os.environ.pop("RUNTHERE_HOME")
        with no_home():
            code, _, err = self.run_command("hosts")
        self.assertEqual(code, ERROR)
        self.assertIn("RUNTHERE_HOME", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("internal error", err)

    def test_runthere_home_is_enough_to_run_commands(self):
        with no_home():
            self.assertEqual(user_home(), None)
            self.assertEqual(home(), self.root / "home")
            code, _, err = self.run_command("hosts")
        self.assertEqual(code, 0, err)

    def test_a_project_folder_is_checked_without_a_home(self):
        project = self.root / "project"
        project.mkdir()
        with no_home():
            self.assertEqual(cli.project_folder(mock.Mock(dir=str(project))), project)
            self.assertIsNone(manifest.home_held(project))
            download.check_destination(project)
            with self.assertRaises(RunthereError):
                cli.project_folder(mock.Mock(dir="/"))
            self.assertIsNone(check._project(mock.Mock(), Path("/"), 1 << 20))


@unittest.skipIf(os.name == "nt", "closing a descriptor as a shell does needs POSIX")
class ClosedStreamTests(unittest.TestCase):
    def run_closed(self, redirect, *argv):
        root = Path(self.enterContext_dir())
        env = environment(root / "home", HOME=str(root))
        return subprocess.run(
            ["sh", "-c", f'exec "$@" {redirect}', "sh", sys.executable, "-m", "runthere", *argv],
            capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)

    def enterContext_dir(self) -> str:
        import tempfile
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return temporary.name

    def test_pair_and_login_without_stdin_say_there_is_no_input(self):
        for argv in (("pair", "--ip", "127.0.0.1"), ("login",)):
            with self.subTest(argv=argv):
                result = self.run_closed("<&-", *argv)
                self.assertEqual(result.returncode, ERROR, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("internal error", result.stderr)

    def test_json_stays_one_object_without_stderr(self):
        result = self.run_closed("2>&-", "use", "nobody", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["error"]["type"], "usage")


def entry(**changes) -> dict:
    token = security.encode_token("127.0.0.1", 9, "00" * 32, "ab" * 16)
    return {key: value for key, value in {"token": token, **changes}.items() if value is not None}


class DamagedEntryTests(Command):
    def write(self, **hosts) -> Path:
        home().mkdir(parents=True, exist_ok=True)
        path = home() / "hosts.json"
        write_json(path, {"default": "good", "hosts": hosts})
        return path

    def saved(self) -> dict:
        return json.loads((home() / "hosts.json").read_text())

    def test_forget_removes_only_the_damaged_entry(self):
        self.write(good=entry(), bad=entry(token=None))
        code, _, err = self.run_command("forget", "bad")
        self.assertEqual(code, 0, err)
        self.assertEqual(list(self.saved()["hosts"]), ["good"])
        self.assertEqual(self.saved()["hosts"]["good"], entry())

    def test_rename_keeps_everything_but_the_name(self):
        good = entry(addresses=[["10.0.0.7", 9]], hostname="h")
        path = self.write(good=good, other=entry(), bad=entry(token=None))
        for old, new, default in (("good", "best", "best"), ("other", "spare", "best")):
            code, out, err = self.run_command("rename", old, new)
            self.assertEqual((code, out), (0, ""), err)
            self.assertIn(f"'{new}'", err)
            self.assertEqual(self.saved()["default"], default)
        self.assertEqual(list(self.saved()["hosts"].items()),
                         [("best", good), ("spare", entry()), ("bad", entry(token=None))])
        before = path.read_bytes()
        for old, new, said in (("best", "spare", "already saved"), ("best", "best", "already saved"),
                               ("best", "bad", "already saved"), ("best", "-x", "not a usable name"),
                               ("good", "new", "no saved worker"), ("", "new", "non-empty"),
                               ("bad", "new", "runthere forget bad")):
            with self.subTest(old=old, new=new):
                code, _, err = self.run_command("rename", "--", old, new)
                self.assertNotEqual(code, 0)
                self.assertIn(said, err)
                self.assertEqual(path.read_bytes(), before)

    def test_use_and_hosts_work_and_the_entry_is_kept(self):
        self.write(good=entry(), other=entry(), bad=entry(addresses=[["h", "x"]]))
        code, out, err = self.run_command("hosts")
        self.assertEqual(code, 0, err)
        self.assertIn("good", out)
        self.assertIn("'bad'", err)
        self.assertIn("runthere forget bad", err)
        code, _, err = self.run_command("use", "other")
        self.assertEqual(code, 0, err)
        saved = self.saved()
        self.assertEqual((saved["default"], set(saved["hosts"])), ("other", {"good", "other", "bad"}))
        self.assertNotIn("damaged", saved)

    def test_naming_the_damaged_worker_says_how_to_fix_it(self):
        self.write(good=entry(), bad=entry(token=None))
        code, _, err = self.run_command("address", "bad")
        self.assertEqual(code, ERROR)
        self.assertIn("'bad'", err)
        self.assertIn("runthere forget bad", err)
        self.assertNotIn("Move it away", err)

    def test_a_new_pairing_does_not_replace_a_damaged_entry(self):
        self.write(good=entry(), bad=entry(token=None))
        name = cli.save_host("bad", entry()["token"])
        self.assertEqual(name, "bad-2")
        self.assertNotIn("token", self.saved()["hosts"]["bad"])

    def test_a_file_that_is_not_a_list_of_workers_is_still_damaged(self):
        for content in ("{bad", "[]", '{"default": "a", "hosts": []}'):
            with self.subTest(content=content):
                home().mkdir(parents=True, exist_ok=True)
                (home() / "hosts.json").write_text(content)
                code, _, err = self.run_command("hosts")
                self.assertEqual(code, ERROR)
                self.assertIn("hosts.json is damaged", err)

    def test_new_token_survives_a_damaged_listen_file(self):
        from runthere.store import server_dir
        for content in ("{trunc", "[]", "{}"):
            with self.subTest(content=content):
                (server_dir() / "listen.json").write_text(content)
                code, out, err = self.run_command("new-token", "--ip", "127.0.0.1")
                self.assertEqual(code, 0, err)
                self.assertNotIn("Traceback", err)
                self.assertTrue(any(line.startswith("rt_") for line in out.splitlines()))


if __name__ == "__main__":
    unittest.main()
