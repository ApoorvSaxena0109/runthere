"""A job's display name travels with the job, without changing which job runs."""

import json
from unittest import mock

from commandcase import JsonCase
from workercase import WorkerCase, job_body

from runthere import server
from runthere.client import _plain_job


class JobNames(JsonCase):
    def test_name_in_history_and_details(self):
        name = "基线 run"
        done = self.json("run", "--json", "--name", name, "--", "echo", "ok")
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["job"]["name"], name)
        self.assertTrue(done["data"]["name_kept"])
        job_id = done["job"]["id"]
        self.assertIn(name, self.ok("jobs"))
        self.assertIn(name, self.ok("jobs", job_id))
        self.assertEqual(self.json("jobs", "--json")["data"]["jobs"][0]["name"], name)
        self.assertEqual(self.json("jobs", job_id, "--json")["job"]["name"], name)

    def test_another_name_alone_attaches_and_preserves_the_first_name(self):
        first = self.ok("run", "-d", "--name", "one", "--", "sleep", "30").strip()
        self.addCleanup(self.cli, "cancel", first)
        again = self.cli("run", "--json", "-d", "--name", "two", "--", "sleep", "30")
        self.assertEqual(again.returncode, 0, again.stderr)
        reply = json.loads(again.stdout)
        self.assertTrue(reply["data"]["attached"])
        self.assertFalse(reply["data"]["name_kept"])
        self.assertEqual((reply["job"]["id"], reply["job"]["name"]), (first, "one"))
        self.assertIn("one", again.stderr)
        other = self.json("run", "-d", "--new", "--name", "two", "--json", "--", "sleep", "30")
        self.assertFalse(other["data"]["attached"])
        self.assertEqual(other["job"]["name"], "two")
        self.ok("cancel", other["job"]["id"])

    def test_old_worker_still_runs_the_job(self):
        original = server._submission

        def old_submission(data, fold):
            spec = original(data, fold)
            spec.pop("name", None)
            return spec

        with mock.patch.object(server, "_submission", old_submission):
            result = self.cli("run", "--name", "baseline", "--", "echo", "done")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "done")
        self.assertIn("did not keep", result.stderr)

    def test_bad_name_is_a_usage_error(self):
        for value in ("", "  ", "x" * 65, "one\ntwo"):
            with self.subTest(value=value):
                result = self.json("run", "--json", "--name", value, "--", "true")
                self.assertEqual(result["error"]["type"], "usage")
        self.assertEqual(self.json("jobs", "--json")["data"]["jobs"], [])


class WorkerNames(WorkerCase):
    def test_check_name_on_both_sides(self):
        worker = self.worker()
        for name in (False, 1, None, [], " ", "\x1b[2J", "a\u202eb", "x" * 65):
            with self.subTest(name=name):
                status, _ = self.post(worker, "/v1/jobs", job_body(name=name))
                self.assertEqual(status, 400)
                self.assertNotIn("name", _plain_job({"name": name}))
        self.assertEqual(worker.jobs(), [])
        status, reply = self.post(worker, "/v1/jobs", job_body(name="x" * 64))
        self.assertEqual(status, 201)
        self.assertEqual(reply["job"]["name"], "x" * 64)
        self.wait(worker, reply["job"]["id"])
