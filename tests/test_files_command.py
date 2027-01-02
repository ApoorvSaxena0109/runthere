"""`runthere files`: what the worker keeps for a client (uploaded files, job folders), and
freeing it. A real worker in a thread."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, cli, server


def invoke(worker, *argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(cli, "connect", return_value=worker), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class FilesCase(WorkerCase):
    def setUp(self):
        super().setUp()
        self.client = self.worker()
        (self.project / "data.bin").write_bytes(b"x" * 50_000)
        (self.project / "notes.txt").write_text("hello")

    def run_(self, command="true"):
        job = self.client.submit(self.project, ["sh", "-c", command]).job
        return self.wait(self.client, job["id"])


class StorageTests(FilesCase):
    def test_a_new_client_holds_nothing(self):
        found = self.client.storage()
        self.assertEqual(found["cache"], {"files": 0, "bytes": 0})
        self.assertEqual(found["jobs"], [])
        self.assertGreater(found["disk_free"], 0)

    def test_uploaded_files_and_job_folders_are_counted(self):
        job = self.run_("echo out > made.txt")
        found = self.client.storage()
        self.assertEqual(found["cache"]["files"], 2)
        self.assertEqual(found["cache"]["bytes"], 50_005)
        (row,) = found["jobs"]
        self.assertEqual((row["id"], row["state"]), (job["id"], "succeeded"))
        self.assertGreaterEqual(row["bytes"], 50_000)  # its folder holds the project
        self.assertFalse(row["workspace"])

    def test_a_job_that_keeps_a_workspace_says_so(self):
        job = self.client.submit(self.project, ["true"], keep_workspace=True).job
        self.wait(self.client, job["id"])
        (row,) = self.client.storage()["jobs"]
        self.assertTrue(row["workspace"])

    def test_the_newest_job_is_first(self):
        first, second = self.run_(), self.run_("echo two")
        ids = [row["id"] for row in self.client.storage()["jobs"]]
        self.assertEqual(ids, [second["id"], first["id"]])

    def test_another_clients_files_are_not_shown(self):
        self.run_()
        other = self.worker()
        self.assertEqual(other.storage()["cache"]["files"], 0)
        self.assertEqual(other.storage()["jobs"], [])


class FreeCacheTests(FilesCase):
    def test_the_cache_is_deleted_and_the_next_run_sends_it_again(self):
        self.run_()
        freed = self.client.free_cache()
        self.assertEqual(freed, {"files": 2, "bytes": 50_005})
        self.assertEqual(self.client.storage()["cache"], {"files": 0, "bytes": 0})
        again = self.client.submit(self.project, ["true"], new=True)
        self.assertEqual(again.sent_files, 2)  # nothing was kept to skip
        self.wait(self.client, again.job["id"])
        self.assertEqual(self.client.storage()["cache"]["files"], 2)

    def test_it_is_refused_while_a_job_is_not_finished(self):
        job = self.client.submit(self.project, ["sleep", "30"]).job
        with self.assertRaisesRegex(RunthereError, "not finished"):
            self.client.free_cache()
        self.assertEqual(self.client.storage()["cache"]["files"], 2)  # nothing was deleted
        self.client.cancel(job["id"])
        self.wait(self.client, job["id"])
        self.assertEqual(self.client.free_cache()["files"], 2)

    def test_another_clients_cache_is_left_alone(self):
        self.run_()
        other = self.worker()
        self.assertEqual(other.free_cache(), {"files": 0, "bytes": 0})
        self.assertEqual(self.client.storage()["cache"]["files"], 2)

    def test_freeing_an_empty_cache_is_not_an_error(self):
        self.assertEqual(self.client.free_cache(), {"files": 0, "bytes": 0})


class CommandTests(FilesCase):
    def test_the_listing(self):
        self.run_()
        code, out, err = invoke(self.client, "files")
        self.assertEqual(code, 0, err)
        self.assertIn("2 files, 49 KB", err)
        self.assertIn("Your jobs: 1 (0 not finished)", err)
        self.assertIn("succeeded", out)
        self.assertIn("runthere files free --cache", err)

    def test_json(self):
        job = self.run_()
        code, out, err = invoke(self.client, "files", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)["data"]
        self.assertEqual(data["cache"]["files"], 2)
        self.assertEqual([row["id"] for row in data["jobs"]], [job["id"]])

    def test_free_cache(self):
        self.run_()
        code, _, err = invoke(self.client, "files", "free", "--cache")
        self.assertEqual(code, 0, err)
        self.assertIn("Deleted 2 uploaded files", err)
        self.assertEqual(self.client.storage()["cache"]["files"], 0)
        self.assertEqual(len(self.client.jobs()), 1)  # the job itself stays

    def test_free_jobs_removes_finished_jobs_only(self):
        done = self.run_()
        running = self.client.submit(self.project, ["sleep", "30"], new=True).job
        code, _, err = invoke(self.client, "files", "free", "--jobs")
        self.assertEqual(code, 0, err)
        left = [job["id"] for job in self.client.jobs()]
        self.assertEqual(left, [running["id"]])
        self.assertNotIn(done["id"], left)
        self.client.cancel(running["id"])

    def test_the_options_must_fit_the_action(self):
        for argv, said in ((("files", "free"), "free needs --cache, --jobs or both"),
                           (("files", "--cache"), "go with `free`")):
            code, _, err = invoke(self.client, *argv)
            self.assertEqual(code, 2)
            self.assertIn(said, err)


class UntrustedReplyTests(FilesCase):
    """What the worker says is shown in a terminal and passed on as runthere's own JSON."""

    def files(self, reply, *argv):
        with mock.patch.object(type(self.client), "_reply", return_value=reply):
            return invoke(self.client, "files", *argv)

    def test_text_cannot_steer_the_terminal(self):
        evil = "\x1b]0;owned\x07\x1b[2Jdone"
        row = {"id": evil, "state": evil, "created": 1.0, "bytes": 5, "workspace": False}
        good = {**row, "id": "0123456789ab", "workspace": evil}
        code, out, err = self.files({"cache": {"files": evil, "bytes": 1}, "jobs": [row, good],
                                     "disk_free": 10})
        self.assertEqual(code, 0, err)
        self.assertIn("0123456789ab", out)
        self.assertNotIn("\x1b", out + err)
        self.assertNotIn("\x07", out + err)

    def test_fields_of_another_type_count_as_not_told(self):
        row = {"id": "0123456789ab", "state": ["x"], "created": "soon", "bytes": "many",
               "workspace": 3}
        for reply in ([], {"cache": [1], "jobs": 7, "disk_free": "x"}, {"jobs": [{"id": "a"}, 4]},
                      {"cache": {"files": -1, "bytes": 1.5}, "jobs": [row], "disk_free": True}):
            with self.subTest(reply=reply):
                code, _, err = self.files(reply)
                self.assertEqual(code, 0, err)
                code, out, err = self.files(reply, "--json")
                self.assertEqual(code, 0, err)
                data = json.loads(out)["data"]
                self.assertEqual(data["cache"], {"files": 0, "bytes": 0})
                self.assertIsNone(data["disk_free"])
                self.assertEqual([(job["state"], job["created"], job["bytes"], job["workspace"])
                                  for job in data["jobs"]],
                                 [("", None, None, False)] * len(data["jobs"]))

    def test_freeing_checks_the_reply_too(self):
        for reply in ([], {"files": "\x1b[2J", "bytes": "x"}):
            code, _, err = self.files(reply, "free", "--cache")
            self.assertEqual(code, 0, err)
            self.assertIn("Deleted 0 uploaded files", err)
            self.assertNotIn("\x1b", err)


class OlderWorkerTests(FilesCase):
    def test_a_worker_without_the_command_is_named_as_the_older_one(self):
        gone = server.ApiError(404, "not found")
        with mock.patch.object(server, "__version__", "0.1.5"), \
                mock.patch.object(server.Handler, "_storage", side_effect=gone), \
                mock.patch.object(server.Handler, "_free_cache", side_effect=gone):
            for argv in (("files",), ("files", "free", "--cache")):
                with self.subTest(argv=argv):
                    code, _, err = invoke(self.client, *argv)
                    self.assertEqual(code, 125)
                    self.assertIn("runs runthere 0.1.5", err)
                    self.assertIn("needs 0.1.6", err)
                    self.assertIn("The worker is older: upgrade runthere there", err)


if __name__ == "__main__":
    unittest.main()
